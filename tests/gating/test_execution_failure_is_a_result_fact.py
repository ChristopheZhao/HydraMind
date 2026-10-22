"""An execution failure is a result fact, not a legality failure (WP2a).

The gate reports declared checks only; binding is refused by admission before
any gate runs. A harness FAIL proposal is authorized like any other proposal.
"""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    CheckCategory,
    CheckStatus,
    ControlPlane,
    EpisodeAdmissionError,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    GateDisposition,
    GateRoute,
    InMemorySessionStore,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from tests.orchestration.test_goal_repair_runtime import _autonomous_session_with_decision


def _control() -> ControlPlane:
    registry = GateRegistry(
        (),
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    )
    return ControlPlane(
        SessionService(InMemorySessionStore()),
        gate_fn=registry.to_gate_fn(),
    )


async def _declared_session(control: ControlPlane) -> str:
    session = await control.service.create_session(
        WorkflowBlueprint(
            name="execution-failure",
            nodes=(
                WorkflowNodeSpec(key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    return session.id


def _failed_outcome(
    session_id: str,
    execution_id: str,
    *,
    lease_token: str | None = None,
) -> ExecutionEpisodeOutcome:
    report = AgentReport(
        node_key="work",
        agent_id="writer",
        harness_id="test-harness",
        execution_id=execution_id,
        trace_id="trace-work",
        lease_token=lease_token,
        error="provider returned 500",
    )
    return ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key="work",
        execution_id=execution_id,
        trace_id="trace-work",
        harness_id="test-harness",
        lease_token=lease_token,
        report=report,
        failure=FailureCategory.MODEL_ERROR,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="work",
                kind=ProposedTransitionKind.FAIL,
                reason="provider returned 500",
            ),
        ),
    )


@pytest.mark.asyncio
async def test_declared_execution_failure_is_authorized_and_fails_the_session() -> None:
    control = _control()
    session_id = await _declared_session(control)
    execution = await control.open_node_execution(
        session_id,
        "work",
        harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-work",
    )

    decision = await control.consume_execution_outcome(
        session_id, _failed_outcome(session_id, execution.id)
    )

    stored = await control.service.get_session(session_id)
    result = stored.nodes["work"].latest_attempt().committed_gate_result
    assert result is not None
    assert result.disposition is GateDisposition.AUTHORIZE_PROPOSAL
    assert all(
        not (fact.category is CheckCategory.LEGALITY and fact.status is CheckStatus.FAILED)
        for fact in result.evaluator_results
    )
    assert "execution_integrity" not in {fact.evaluator_ref for fact in result.evaluator_results}
    # Declared recipe rule, not a gate judgment: a failed node fails the session.
    assert decision.kind is RuntimeDecisionKind.FAIL
    assert stored.nodes["work"].status is NodeStatus.FAILED
    assert stored.status is SessionStatus.FAILED
    assert stored.error_message == "provider returned 500"


@pytest.mark.asyncio
async def test_unbound_outcome_is_refused_by_admission_before_any_gate() -> None:
    control = _control()
    session_id = await _declared_session(control)
    execution = await control.open_node_execution(
        session_id,
        "work",
        harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-work",
    )
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    for outcome in (
        _failed_outcome(session_id, execution.id, lease_token="forged-lease"),
        _failed_outcome(session_id, "foreign-execution"),
    ):
        with pytest.raises(EpisodeAdmissionError):
            await control.consume_execution_outcome(session_id, outcome)

    after = await control.service.get_session(session_id)
    assert after.model_dump(mode="json") == before
    assert after.nodes["work"].status is NodeStatus.RUNNING
    assert after.nodes["work"].latest_attempt().committed_gate_result is None


@pytest.mark.asyncio
async def test_execution_failure_with_a_failed_delivery_check_reaches_the_orchestrator() -> None:
    _control_plane, _session_id, decision = await _autonomous_session_with_decision(
        report_error="harness reported an execution error"
    )

    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate is not None
    assert decision.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    assert {
        (fact.category, fact.status) for fact in decision.gate.result.evaluator_results
    } == {(CheckCategory.DELIVERY, CheckStatus.FAILED)}
