"""Tests for built-in safety/mechanism evaluators."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from hydramind.control import (
    AgentReport,
    CheckCategory,
    CheckStatus,
    ExecutionEpisodeOutcome,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SessionStatus,
    WorkflowBlueprint,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import GateContract, SchemaCheckEvaluator


def _session() -> RuntimeSession:
    blueprint = WorkflowBlueprint(name="t", nodes=())
    return RuntimeSession(
        runtime_format="node-execution-1",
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


@pytest.mark.asyncio
async def test_schema_check_passes_on_valid_payload() -> None:
    evaluator = SchemaCheckEvaluator(GateContract(ref="check"), _ExpectedOutput)
    result = await evaluator.evaluate(
        _session(),
        NodeState(key="a"),
        _outcome({"title": "ok", "score": 5}),
    )
    assert (result.category, result.status) == (CheckCategory.DELIVERY, CheckStatus.PASSED)


@pytest.mark.asyncio
async def test_schema_check_reports_failed_delivery_on_invalid_payload() -> None:
    evaluator = SchemaCheckEvaluator(GateContract(ref="check"), _ExpectedOutput)
    result = await evaluator.evaluate(
        _session(),
        NodeState(key="a"),
        _outcome({"title": "ok"}),
    )
    assert (result.category, result.status) == (CheckCategory.DELIVERY, CheckStatus.FAILED)
    assert result.feedback[0].message == "_ExpectedOutput validation failed"


def test_schema_check_reports_delivery_facts_only() -> None:
    with pytest.raises(ValueError, match="delivery facts only"):
        SchemaCheckEvaluator(
            GateContract(ref="check", category=CheckCategory.LEGALITY), _ExpectedOutput
        )


def test_gate_judgment_evaluators_are_not_exported() -> None:
    # ADR-0015 D4/WP2: HITL is a declared decision point and a timeout is a
    # runtime fact; neither is a gate evaluator.
    import hydramind.gating as gating

    assert not hasattr(gating, "HumanInLoopEvaluator")
    assert not hasattr(gating, "TimeoutEvaluator")
