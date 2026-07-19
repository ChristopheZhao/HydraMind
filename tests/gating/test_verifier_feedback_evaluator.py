"""Verifier feedback gate evaluator."""

from __future__ import annotations

import pytest

from hydramind.control import (
    AgentReport,
    ControlPlane,
    EffectRequestScope,
    FeedbackRecord,
    GateOutcome,
    InMemorySessionStore,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    ToolExecutionStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator
from hydramind.orchestration import ExecutionPlan, GoalSpec, PlanTaskSpec
from tests.goal_control import goal_session_service


def _blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="verify",
        nodes=(WorkflowNodeSpec(key="write", role="writer"),),
    )


async def _record_successful_tool(
    service: SessionService,
    session_id: str,
    execution_id: str,
) -> None:
    request = await service.prepare_effect_request(
        session_id,
        execution_id,
        tool_call_id="call-search",
        tool_name="search.web",
        round_no=1,
        arguments={},
        effect_scope=EffectRequestScope(
            risk_class="read_only",
            side_effect_class="none",
            idempotency_scope="request",
        ),
    )
    await service.mark_effect_request_dispatched(
        session_id,
        request.request_id,
        execution_id=execution_id,
        tool_call_id="call-search",
        intent_digest=request.intent_digest,
    )
    await service.complete_effect_request(
        session_id,
        request.request_id,
        execution_id=execution_id,
        tool_call_id="call-search",
        intent_digest=request.intent_digest,
        is_error=False,
        result_content='{"success": true}',
    )


@pytest.mark.asyncio
async def test_verifier_feedback_evaluator_skips_reports_without_verifiers() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_blueprint())
    node = session.nodes["write"]
    evaluator = VerifierFeedbackEvaluator()

    gate = await evaluator.evaluate(
        session,
        node,
        AgentReport(node_key="write", agent_id="writer", output={"ok": True}),
    )

    assert gate is None


@pytest.mark.asyncio
async def test_verifier_feedback_evaluator_passes_when_all_verifiers_pass() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_blueprint())
    node = session.nodes["write"]
    evaluator = VerifierFeedbackEvaluator()

    gate = await evaluator.evaluate(
        session,
        node,
        AgentReport(
            node_key="write",
            agent_id="writer",
            verifier_results=(VerifierResult(name="artifact", passed=True),),
        ),
    )

    assert gate is not None
    assert gate.outcome is GateOutcome.PASS
    assert gate.detail["failed_verifiers"] == []


@pytest.mark.asyncio
async def test_verifier_feedback_evaluator_halts_with_failed_evidence() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_blueprint())
    node = session.nodes["write"]
    evaluator = VerifierFeedbackEvaluator()

    gate = await evaluator.evaluate(
        session,
        node,
        AgentReport(
            node_key="write",
            agent_id="writer",
            verifier_results=(
                VerifierResult(
                    name="artifact",
                    passed=False,
                    repair_instruction="write report artifact",
                ),
            ),
            feedback=(
                FeedbackRecord(
                    source="artifact",
                    message="report.md missing",
                    target_node_key="write",
                    severity="error",
                ),
            ),
        ),
    )

    assert gate is not None
    assert gate.outcome is GateOutcome.REQUIRES_DECISION
    assert gate.detail["failed_verifiers"][0]["name"] == "artifact"
    assert gate.detail["feedback"][0]["message"] == "report.md missing"


@pytest.mark.asyncio
async def test_control_plane_pauses_on_failed_verifier_feedback() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_blueprint())
    registry = GateRegistry([VerifierFeedbackEvaluator()])
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())

    decision = await plane.open_runtime_decision(
        session.id,
        AgentReport(
            node_key="write",
            agent_id="writer",
            output={"draft": "v1"},
            verifier_results=(
                VerifierResult(name="quality", passed=False, score=0.2),
            ),
        ),
    )
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert stored.status is SessionStatus.WAITING_GATE
    assert stored.nodes["write"].latest_gate().detail["failed_verifiers"][0]["score"] == 0.2


@pytest.mark.asyncio
async def test_required_tool_feedback_halts_when_missing_tool_has_no_pending_node() -> None:
    service = goal_session_service()
    session = await service.create_goal_session(
        ExecutionPlan(
            name="required-tools",
            goal=GoalSpec(
                objective="Use required tools",
                available_tools=("search.web", "image.generate"),
                required_tools=("search.web", "image.generate"),
            ),
            tasks=(
                PlanTaskSpec(
                    key="search", role="researcher", tools=("search.web",)
                ),
            ),
        ).to_goal_workflow_proposal()
    )
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "search")
    execution = await service.start_node_execution(session.id, "search")
    await _record_successful_tool(service, session.id, execution.id)
    stored = await service.get_session(session.id)
    evaluator = VerifierFeedbackEvaluator()

    gate = await evaluator.evaluate(
        stored,
        stored.nodes["search"],
        AgentReport(node_key="search", agent_id="researcher", output={"ok": True}),
    )

    assert gate is not None
    assert gate.outcome is GateOutcome.REQUIRES_DECISION
    assert gate.detail["failed_verifiers"][0]["name"] == "required_tools.completed"
    assert gate.detail["required_tool_progress"]["completed_tools"] == ["search.web"]
    assert gate.detail["required_tool_progress"]["missing_tools"] == ["image.generate"]
    assert gate.detail["feedback"][0]["suggested_action"] == "replan"


@pytest.mark.asyncio
async def test_required_tool_feedback_skips_when_pending_node_covers_missing_tool() -> None:
    service = goal_session_service()
    session = await service.create_goal_session(
        ExecutionPlan(
            name="required-tools",
            goal=GoalSpec(
                objective="Use required tools",
                available_tools=("search.web", "image.generate"),
                required_tools=("search.web", "image.generate"),
            ),
            tasks=(
                PlanTaskSpec(
                    key="search", role="researcher", tools=("search.web",)
                ),
                PlanTaskSpec(
                    key="image",
                    role="executor",
                    requires=("search",),
                    tools=("image.generate",),
                ),
            ),
        ).to_goal_workflow_proposal()
    )
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "search")
    execution = await service.start_node_execution(session.id, "search")
    await _record_successful_tool(service, session.id, execution.id)
    stored = await service.get_session(session.id)
    tool = stored.nodes["search"].latest_attempt().tool_executions[-1]
    evaluator = VerifierFeedbackEvaluator()

    gate = await evaluator.evaluate(
        stored,
        stored.nodes["search"],
        AgentReport(node_key="search", agent_id="researcher", output={"ok": True}),
    )

    assert tool.status is ToolExecutionStatus.SUCCEEDED
    assert gate is None


@pytest.mark.asyncio
async def test_goal_required_tool_feedback_rejects_corrupted_authoritative_plan() -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    session = await service.create_goal_session(
        ExecutionPlan(
            name="required-tools",
            goal=GoalSpec(
                objective="Use required tools",
                available_tools=("search.web",),
                required_tools=("search.web",),
            ),
            tasks=(
                PlanTaskSpec(
                    key="search", role="researcher", tools=("search.web",)
                ),
            ),
        ).to_goal_workflow_proposal()
    )
    corrupted = await store.get(session.id)
    assert corrupted is not None
    corrupted.workflow_blueprint = corrupted.workflow_blueprint.model_copy(
        update={"name": "corrupted"}
    )
    await store.put(corrupted)
    stored = await service.get_session(session.id)

    with pytest.raises(ValueError, match="authoritative workflow digest"):
        await VerifierFeedbackEvaluator().evaluate(
            stored,
            stored.nodes["search"],
            AgentReport(node_key="search", agent_id="researcher"),
        )
