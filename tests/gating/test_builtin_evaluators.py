"""Tests for built-in safety/mechanism evaluators."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from hydramind.control import (
    AgentReport,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    GateVerdict,
    NodeAttempt,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SessionStatus,
    WorkflowBlueprint,
)
from hydramind.control.states import AttemptStatus, SessionOrchestration
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import (
    GateContract,
    HumanInLoopEvaluator,
    SchemaCheckEvaluator,
    TimeoutEvaluator,
)


def _session() -> RuntimeSession:
    blueprint = WorkflowBlueprint(name="t", nodes=())
    return RuntimeSession(
        id="session-builtin-gates",
        workflow_name="t",
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        status=SessionStatus.RUNNING,
        orchestration=SessionOrchestration.DECLARED,
    )


def _outcome(output: dict | None = None, *, node_key: str = "a") -> ExecutionEpisodeOutcome:
    report = AgentReport(
        node_key=node_key,
        agent_id="test-agent",
        harness_id="test-harness",
        execution_id="execution-builtin-gates",
        trace_id="trace-builtin-gates",
        output=output or {},
    )
    return ExecutionEpisodeOutcome(
        session_id="session-builtin-gates",
        node_key=node_key,
        execution_id="execution-builtin-gates",
        trace_id="trace-builtin-gates",
        harness_id="test-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key=node_key,
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )


class _ExpectedOutput(BaseModel):
    title: str
    score: int


def _attempt(*, status: AttemptStatus = AttemptStatus.RUNNING) -> NodeAttempt:
    return NodeAttempt(
        node_key="a",
        harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        status=status,
    )


@pytest.mark.asyncio
async def test_schema_check_passes_on_valid_payload() -> None:
    evaluator = SchemaCheckEvaluator(GateContract(ref="check"), _ExpectedOutput)
    result = await evaluator.evaluate(
        _session(),
        NodeState(key="a"),
        _outcome({"title": "ok", "score": 5}),
    )
    assert result.verdict is GateVerdict.PASS


@pytest.mark.asyncio
async def test_schema_check_requires_decision_on_invalid_payload() -> None:
    evaluator = SchemaCheckEvaluator(GateContract(ref="check"), _ExpectedOutput)
    result = await evaluator.evaluate(
        _session(),
        NodeState(key="a"),
        _outcome({"title": "ok"}),
    )
    assert result.verdict is GateVerdict.REQUIRES_DECISION
    assert result.feedback[0].message == "_ExpectedOutput validation failed"


@pytest.mark.asyncio
async def test_timeout_without_running_attempt_returns_none() -> None:
    evaluator = TimeoutEvaluator(GateContract(ref="timeout", timeout_seconds=1.0))

    no_attempt = await evaluator.evaluate(
        _session(), NodeState(key="a"), _outcome()
    )
    finished = await evaluator.evaluate(
        _session(),
        NodeState(
            key="a",
            attempts=[_attempt(status=AttemptStatus.SUCCEEDED)],
        ),
        _outcome(),
    )

    assert no_attempt is None
    assert finished is None


@pytest.mark.asyncio
async def test_timeout_within_budget_returns_pass() -> None:
    evaluator = TimeoutEvaluator(GateContract(ref="timeout", timeout_seconds=60.0))
    node = NodeState(key="a", attempts=[_attempt()])

    result = await evaluator.evaluate(_session(), node, _outcome())

    assert result is not None
    assert result.verdict is GateVerdict.PASS


@pytest.mark.asyncio
async def test_timeout_exceeded_requires_decision() -> None:
    evaluator = TimeoutEvaluator(GateContract(ref="timeout", timeout_seconds=0.001))
    attempt = _attempt()
    object.__setattr__(attempt, "started_at", datetime.now(UTC) - timedelta(seconds=5))
    node = NodeState(key="a", attempts=[attempt])

    result = await evaluator.evaluate(_session(), node, _outcome())

    assert result is not None
    assert result.verdict is GateVerdict.REQUIRES_DECISION
    assert result.reason_code == "attempt_timed_out"


def test_timeout_requires_timeout_seconds_in_contract() -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        TimeoutEvaluator(GateContract(ref="timeout"))


@pytest.mark.asyncio
async def test_human_in_loop_emits_typed_feedback() -> None:
    evaluator = HumanInLoopEvaluator(
        GateContract(
            ref="review",
            description="please review",
            applies_to_nodes=("publish",),
        )
    )

    result = await evaluator.evaluate(
        _session(),
        NodeState(key="publish"),
        _outcome(node_key="publish"),
    )

    assert result.verdict is GateVerdict.REQUIRES_DECISION
    assert result.feedback[0].message == "please review"
