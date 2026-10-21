"""WP2a: reaching an iteration's turn limit ends the loop and hands back a result.

There is no resource-exhaustion failure: the ReAct tool loop records the calls
it did not execute, and the explicit-submit loop hands back an unsubmitted
result. Whether that result meets the node's requirements is a declared
check's fact, routed by the fixed Control table.
"""

from __future__ import annotations

from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    CheckStatus,
    ControlPlane,
    ExecutionEpisodeOutcome,
    FailureCategory,
    GatePolicyMode,
    GateRoute,
    GoalWorkflowProposal,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeState,
    NodeStatus,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_contracts import GateEvaluatorResult
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateContract, GateRegistry
from hydramind.harness import StopReason, ToolCall
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.agent import ExecutionHarnessDependencies
from hydramind.orchestration.explicit_submit_execution_harness import (
    ExplicitSubmitExecutionHarness,
)
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolContext, ToolExecutionResult, ToolRegistry
from tests.goal_control import goal_execution_profile


def _submit_factory(deps: ExecutionHarnessDependencies) -> ExplicitSubmitExecutionHarness:
    return ExplicitSubmitExecutionHarness(
        execution=deps.execution,
        context_builder=deps.context_builder,
        tool_provider=deps.tool_provider,
        tool_loop=deps.tool_loop,
        collaboration=deps.collaboration,
        report_builder=deps.report_builder,
        verifier_runner=deps.verifier_runner,
        max_tool_rounds=deps.max_tool_rounds,
    )


def _echo_registry(executed: list[Any]) -> ToolRegistry:
    async def echo(args: Any, context: Any) -> ToolExecutionResult:
        del context
        executed.append(args["value"])
        return ToolExecutionResult.ok({"echo": args["value"]})

    tools = ToolRegistry(default_context=ToolContext(dry_run=False))
    tools.register_function(
        name="test.echo",
        description="echo",
        input_schema={"type": "object", "additionalProperties": True},
        handler=echo,
    )
    return tools


def _echo_call(call_id: str, value: int) -> ScriptedTurn:
    return ScriptedTurn(
        content="",
        tool_calls=(ToolCall(id=call_id, name="test.echo", arguments={"value": value}),),
        stop_reason=StopReason.TOOL_USE,
    )


def _no_gate_control(service: SessionService) -> ControlPlane:
    return ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )


def _single_node(policy: NodeGatePolicy = BUILTIN_NO_GATE_POLICY) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="turn-limit",
        nodes=(WorkflowNodeSpec(key="work", role="worker", gate_policy=policy),),
    )


def _admitted(session: RuntimeSession) -> ExecutionEpisodeOutcome:
    attempt = session.nodes["work"].latest_attempt()
    assert attempt is not None and attempt.admitted_outcome is not None
    return attempt.admitted_outcome


@pytest.mark.asyncio
async def test_tool_turn_limit_hands_back_the_report_with_unexecuted_calls() -> None:
    executed: list[Any] = []
    tools = _echo_registry(executed)
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[_echo_call("c1", 1), _echo_call("c2", 2)]),
        control=_no_gate_control(service),
        workflow=_single_node(),
        tool_provider=tools,
        tool_runner=tools,
        max_tool_rounds=1,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.COMPLETED
    outcome = _admitted(stored)
    assert outcome.failure is FailureCategory.NONE
    assert outcome.report.error is None
    assert outcome.proposed_transitions[0].kind is ProposedTransitionKind.COMPLETE
    # The first call ran and has evidence; the second never ran and has none.
    assert executed == [1]
    assert [(item.tool_call_id, item.round_no) for item in outcome.tool_evidence] == [("c1", 1)]
    assert len(stored.effect_requests) == 1
    assert outcome.report.output["unexecuted_tool_calls"] == [
        {"id": "c2", "name": "test.echo", "arguments": {"value": 2}}
    ]


@pytest.mark.asyncio
async def test_explicit_submit_turn_limit_hands_back_an_unsubmitted_result() -> None:
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=MockProvider(
            scripted=[ScriptedTurn(content="drafting"), ScriptedTurn(content="still drafting")]
        ),
        control=_no_gate_control(service),
        workflow=_single_node(),
        max_tool_rounds=1,
        execution_harness_factory=_submit_factory,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    outcome = _admitted(await service.get_session(session.id))
    assert outcome.failure is FailureCategory.NONE
    assert outcome.report.error is None
    assert outcome.final_result is None
    assert outcome.proposed_transitions[0].kind is ProposedTransitionKind.COMPLETE
    assert outcome.report.output == {"text": "still drafting", "submitted": False}
    assert outcome.recovery_signals == ()


class _SubmittedCheck:
    """A declared delivery check: the node must hand back a submitted result."""

    name = "submitted"
    contract = GateContract(ref="test.gate.submitted")

    async def evaluate(
        self, session: RuntimeSession, node: NodeState, outcome: ExecutionEpisodeOutcome
    ) -> GateEvaluatorResult:
        del session, node
        submitted = outcome.report.output.get("submitted") is not False
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=self.contract.category,
            status=CheckStatus.PASSED if submitted else CheckStatus.FAILED,
            evidence_refs=outcome.trace_event_refs,
            reason_code="submitted" if submitted else "not_submitted",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("orchestration", "route"),
    [
        (SessionOrchestration.AUTONOMOUS, GateRoute.DELIVERY_FAILED_AUTONOMOUS),
        (SessionOrchestration.DECLARED, GateRoute.DELIVERY_FAILED_DECLARED),
    ],
)
async def test_unsubmitted_result_is_routed_by_the_declared_check(
    orchestration: SessionOrchestration, route: GateRoute
) -> None:
    registry = GateRegistry((_SubmittedCheck(),), profile_ref="test.gate-profile.submitted")
    policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )
    service = SessionService(
        InMemorySessionStore(), goal_workflow_admission=lambda _proposal: None
    )
    workflow = _single_node(policy)
    agent = OrchestratorAgent(
        provider=MockProvider(
            scripted=[ScriptedTurn(content="drafting"), ScriptedTurn(content="still drafting")]
        ),
        control=ControlPlane(service, gate_fn=registry.to_gate_fn()),
        workflow=workflow,
        max_tool_rounds=1,
        execution_harness_factory=_submit_factory,
    )
    if orchestration is SessionOrchestration.AUTONOMOUS:
        session = await service.create_goal_session(
            GoalWorkflowProposal(goal={"objective": "draft"}, blueprint=workflow),
            orchestration=orchestration,
            effective_execution_profile=goal_execution_profile(),
        )
        await service.mark_session_running(session.id)
    else:
        session = await agent.start_session(orchestration=orchestration)

    decision = await agent.run_session(session.id)

    # The episode itself did not fail; the check's fact selects the route row.
    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate_route is route
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.WAITING_GATE
    assert stored.nodes["work"].status is NodeStatus.PENDING_GATE
    assert _admitted(stored).failure is FailureCategory.NONE
