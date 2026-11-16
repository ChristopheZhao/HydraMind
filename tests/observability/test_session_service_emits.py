"""Integration: SessionService emits the expected events when wired to an Emitter."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    CommittedNodeTransitionRef,
    ControlPlane,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    GatePolicyMode,
    HumanDecision,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    ProposedStateTransition,
    ProposedTransitionKind,
    SessionService,
    SessionStatus,
    SessionTransitionKind,
    SessionTransitionProposal,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateContract, GateRegistry
from hydramind.observability import Emitter, ListObserver
from tests.gate_facts import FixedFactEvaluator


def _bp(
    gate_policy: NodeGatePolicy = BUILTIN_NO_GATE_POLICY,
) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="t",
        nodes=(
            WorkflowNodeSpec(key="a", role="x", gate_policy=gate_policy),
            WorkflowNodeSpec(
                key="b",
                role="x",
                requires=("a",),
                gate_policy=gate_policy,
            ),
        ),
    )


def _single_bp() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="single",
        nodes=(
            WorkflowNodeSpec(
                key="a",
                role="x",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _no_gate_plane(service: SessionService) -> ControlPlane:
    registry = GateRegistry(
        (),
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    )
    return ControlPlane(service, gate_fn=registry.to_gate_fn())


async def _consume_node(
    plane: ControlPlane,
    session_id: str,
    *,
    trace_id: str,
    output: dict | None = None,
    error: str | None = None,
):
    execution = await plane.open_node_execution(
        session_id,
        "a",
        harness_id="observability-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id=trace_id,
    )
    assert execution.node_spec_snapshot is not None
    report = AgentReport(
        node_key="a",
        agent_id=execution.node_spec_snapshot.role,
        harness_id=execution.harness_id,
        execution_id=execution.id,
        trace_id=trace_id,
        output=output or {},
        error=error,
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key="a",
        execution_id=execution.id,
        trace_id=trace_id,
        harness_id=execution.harness_id,
        report=report,
        failure=FailureCategory.UNKNOWN if error else FailureCategory.NONE,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="a",
                kind=(
                    ProposedTransitionKind.FAIL
                    if error
                    else ProposedTransitionKind.COMPLETE
                ),
                reason=error or "",
            ),
        ),
    )
    return execution, await plane.consume_execution_outcome(session_id, outcome)


async def _commit_session_complete(
    plane: ControlPlane,
    service: SessionService,
    session_id: str,
) -> None:
    session = await service.get_session(session_id)
    attempt = session.nodes["a"].latest_attempt()
    assert attempt is not None
    assert attempt.admitted_outcome_digest is not None
    assert attempt.committed_gate_result is not None
    assert attempt.transition_authorizations
    proposal = SessionTransitionProposal(
        session_id=session.id,
        kind=SessionTransitionKind.COMPLETE,
        workflow_version=session.workflow_version,
        workflow_digest=session.workflow_digest,
        committed_nodes=(
            CommittedNodeTransitionRef(
                node_key="a",
                execution_id=attempt.id,
                outcome_digest=attempt.admitted_outcome_digest,
                gate_result_id=attempt.committed_gate_result.id,
                transition_authorization_digest=(
                    attempt.transition_authorizations[-1].digest
                ),
            ),
        ),
        result_nodes=("a",),
    )
    await plane.consume_session_transition_proposal(session.id, proposal)


def _wired() -> tuple[SessionService, ListObserver]:
    obs = ListObserver()
    service = SessionService(InMemorySessionStore(), emitter=Emitter([obs]))
    return service, obs


def _manual_review_registry() -> GateRegistry:
    return GateRegistry(
        [FixedFactEvaluator(GateContract(ref="test.gate.manual-review"))],
        profile_ref="test.gate-profile.manual-review",
    )


def _policy_for(registry: GateRegistry) -> NodeGatePolicy:
    profile = registry.profile
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=profile.ref,
        profile_version=profile.version,
        profile_digest=profile.digest,
    )


@pytest.mark.asyncio
async def test_create_session_emits_session_created() -> None:
    service, obs = _wired()
    s = await service.create_session(_bp(), orchestration=SessionOrchestration.DECLARED)
    assert obs.kinds() == ["session_created"]
    assert obs.events[0].session_id == s.id
    assert obs.events[0].detail["workflow_name"] == "t"


@pytest.mark.asyncio
async def test_happy_path_emits_full_lifecycle() -> None:
    service, obs = _wired()
    s = await service.create_session(_single_bp(), orchestration=SessionOrchestration.DECLARED)
    plane = _no_gate_plane(service)
    await _consume_node(plane, s.id, trace_id="trace-a", output={"x": 1})
    await _commit_session_complete(
        plane,
        service,
        s.id,
    )

    kinds = obs.kinds()
    assert kinds == [
        "session_created",
        "session_running",
        "node_started",
        "attempt_started",
        "node_execution_started",
        "node_execution_completed",
        "node_completed",
        "session_completed",
    ]


@pytest.mark.asyncio
async def test_control_events_carry_execution_correlation() -> None:
    service, obs = _wired()
    s = await service.create_session(_single_bp(), orchestration=SessionOrchestration.DECLARED)
    plane = _no_gate_plane(service)
    execution, _decision = await _consume_node(
        plane,
        s.id,
        trace_id="trace-a",
        output={"x": 1},
    )
    await _commit_session_complete(
        plane,
        service,
        s.id,
    )

    correlated = {
        event.kind.value: event
        for event in obs.events
        if event.kind.value
        in {
            "attempt_started",
            "node_execution_started",
            "node_execution_completed",
            "node_completed",
            "session_completed",
        }
    }
    for event in correlated.values():
        assert event.trace_id == "trace-a"
        assert event.execution_id == execution.id


@pytest.mark.asyncio
async def test_execution_lease_events_carry_correlation() -> None:
    service, obs = _wired()
    s = await service.create_session(_bp(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(s.id)
    await service.start_node(s.id, "a")
    execution = await service.start_node_execution(
        s.id,
        "a",
        harness_id="observability-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-a",
    )

    await service.grant_execution_lease(
        s.id,
        "a",
        execution.id,
        owner="worker-1",
        lease_token="lease-1",
    )
    await service.heartbeat_execution_lease(
        s.id,
        execution.id,
        lease_token="lease-1",
    )
    await service.release_execution_lease(
        s.id,
        execution.id,
        lease_token="lease-1",
    )

    lease_events = [
        event
        for event in obs.events
        if event.kind.value.startswith("execution_lease_")
    ]
    assert [event.kind.value for event in lease_events] == [
        "execution_lease_granted",
        "execution_lease_heartbeat",
        "execution_lease_released",
    ]
    for event in lease_events:
        assert event.trace_id == "trace-a"
        assert event.execution_id == execution.id
        assert event.actor == "worker-1"


@pytest.mark.asyncio
async def test_fail_node_emits_failure_events() -> None:
    service, obs = _wired()
    s = await service.create_session(_single_bp(), orchestration=SessionOrchestration.DECLARED)
    plane = _no_gate_plane(service)
    await _consume_node(plane, s.id, trace_id="trace-fail", error="boom")
    failures = [e for e in obs.events if e.kind.value in {"node_failed", "session_failed"}]
    assert len(failures) == 2
    assert failures[0].detail["error"] == "boom"


@pytest.mark.asyncio
async def test_gate_and_decision_emit_events() -> None:
    service, obs = _wired()
    registry = _manual_review_registry()
    s = await service.create_session(_bp(_policy_for(registry)), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())
    execution = await plane.open_node_execution(
        s.id,
        "a",
        harness_id="observability-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-gate",
    )
    assert execution.node_spec_snapshot is not None
    report = AgentReport(
        node_key="a",
        agent_id=execution.node_spec_snapshot.role,
        harness_id="observability-test-harness",
        execution_id=execution.id,
        trace_id="trace-gate",
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=s.id,
        node_key="a",
        execution_id=execution.id,
        trace_id="trace-gate",
        harness_id="observability-test-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="a",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    pending = await plane.consume_execution_outcome(s.id, outcome)
    assert pending.gate is not None
    await plane.submit_decision(
        s.id,
        HumanDecision(
            gate_id=pending.gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=(pending.gate.name,),
            actor="user-1",
        ),
    )
    kinds = obs.kinds()
    assert "gate_recorded" in kinds
    assert "session_waiting_gate" in kinds
    assert "decision_applied" in kinds
    decision_event = next(e for e in obs.events if e.kind.value == "decision_applied")
    assert decision_event.actor == "user-1"
    assert decision_event.detail["resolution"] == "accept"
    assert decision_event.detail["actor_kind"] == "human"
    assert decision_event.detail["route"] == "delivery_failed_declared"
    stored = await service.get_session(s.id)
    assert decision_event.detail["decision_id"] == stored.decisions[-1].id
    assert decision_event.trace_id == "trace-gate"
    assert decision_event.execution_id == execution.id


@pytest.mark.asyncio
async def test_emitter_optional_keeps_service_silent() -> None:
    """When no emitter is provided, S2 backward-compat is preserved."""
    service = SessionService(InMemorySessionStore())  # no emitter
    s = await service.create_session(_bp(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(s.id)
    s2 = await service.get_session(s.id)
    assert s2.status is SessionStatus.RUNNING  # works without telemetry
