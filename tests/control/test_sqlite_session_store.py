"""SQLite SessionStore persistence tests."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    CommittedNodeTransitionRef,
    ControlPlane,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    ProposedStateTransition,
    ProposedTransitionKind,
    SessionService,
    SessionStatus,
    SessionStoreConflictError,
    SessionTransitionKind,
    SessionTransitionProposal,
    SqliteSessionStore,
    TransitionAuthorizationScope,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.interaction_state import TurnStatus
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry


def _blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="sqlite-demo",
        nodes=(WorkflowNodeSpec(key="plan", role="planner"),),
    )


def _team_blueprint() -> WorkflowBlueprint:
    # WP4d (G-02): a "team" interaction needs a team node its labels restate.
    return WorkflowBlueprint(
        name="sqlite-demo",
        nodes=(
            WorkflowNodeSpec(
                key="plan",
                role="planner",
                config={
                    "execution_mode": "team",
                    "mas_team": {
                        "id": "team-before-cancel",
                        "members": [{"id": "writer", "role": "writer"}],
                        "protocol": {"topology": "pipeline"},
                    },
                },
            ),
        ),
    )


def _halt_blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="sqlite-gate-result",
        nodes=(
            WorkflowNodeSpec(
                key="plan",
                role="planner",
            ),
        ),
    )


async def test_sqlite_session_store_persists_runtime_session(tmp_path) -> None:
    db_path = tmp_path / "sessions.sqlite"
    store = SqliteSessionStore(db_path)
    service = SessionService(store)

    created = await service.create_session(_team_blueprint(), input_payload={"topic": "x"}, orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(created.id)
    plane = ControlPlane(service)
    parent = await plane.open_node_execution(
        created.id, "plan", harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="trace-before-cancel",
    )
    interaction_id = durable_interaction_id(created.id, "plan", created.nodes["plan"].assignment_id)
    await plane.start_interaction(
        created.id,
        interaction_id=interaction_id,
        node_key="plan",
        execution_id=parent.id,
        team_id="team-before-cancel",
        protocol_mode="team",
        topology="pipeline",
        member_ids=("writer",),
    )
    leased = await plane.grant_turn_lease(
        created.id,
        interaction_id=interaction_id,
        turn_index=0,
        agent_id="writer",
        owner="worker-before-cancel",
    )
    assert leased.turn_by_index(0).turn_lease_token is not None
    await service.cancel_session(created.id)

    reloaded_service = SessionService(SqliteSessionStore(db_path))
    reloaded = await reloaded_service.get_session(created.id)

    assert reloaded.status is SessionStatus.CANCELLED
    assert reloaded.input_payload == {"topic": "x"}
    assert reloaded.summary_output == {}
    cancelled_turn = reloaded.durable_interactions[interaction_id].turn_by_index(0)
    assert cancelled_turn is not None
    assert cancelled_turn.status is TurnStatus.PENDING
    assert cancelled_turn.turn_lease_token is None
    assert cancelled_turn.turn_lease_owner is None
    assert cancelled_turn.turn_lease_expires_at is None
    assert await store.all_ids() == [created.id]


async def test_sqlite_session_store_rejects_stale_session_versions(tmp_path) -> None:
    store = SqliteSessionStore(tmp_path / "sessions.sqlite")
    service = SessionService(store)
    created = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    first = await store.get(created.id)
    second = await store.get(created.id)
    assert first is not None
    assert second is not None
    assert first.version == second.version == 1

    first.metadata["writer"] = "first"
    await store.put(first)
    assert first.version == 2

    second.metadata["writer"] = "second"
    with pytest.raises(SessionStoreConflictError, match="version conflict"):
        await store.put(second)

    latest = await store.get(created.id)
    assert latest is not None
    assert latest.version == 2
    assert latest.metadata["writer"] == "first"


async def test_sqlite_session_store_delete_and_missing(tmp_path) -> None:
    store = SqliteSessionStore(tmp_path / "sessions.sqlite")
    service = SessionService(store)
    created = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)

    await store.delete(created.id)

    assert await store.get(created.id) is None
    assert await store.all_ids() == []


async def test_sqlite_session_store_supports_memory_database() -> None:
    store = SqliteSessionStore(":memory:")
    service = SessionService(store)

    created = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    reloaded = await store.get(created.id)

    assert reloaded is not None
    assert reloaded.id == created.id


async def test_sqlite_round_trip_preserves_gate_result_identity(tmp_path) -> None:
    db_path = tmp_path / "gate-results.sqlite"
    service = SessionService(SqliteSessionStore(db_path))
    session = await service.create_session(_halt_blueprint(), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service)
    execution = await plane.open_node_execution(
        session.id,
        "plan",
        harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-sqlite-gate",
    )
    report = AgentReport(
        node_key="plan",
        agent_id="planner",
        harness_id="test-harness",
        execution_id=execution.id,
        trace_id="trace-sqlite-gate",
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session.id,
        node_key="plan",
        execution_id=execution.id,
        trace_id="trace-sqlite-gate",
        harness_id="test-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="plan",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    decision = await plane.consume_execution_outcome(session.id, outcome)
    assert decision.gate is not None
    gate = decision.gate
    result = gate.result
    assert gate.halting_fact.status.value == "unverifiable"
    reloaded = await SessionService(SqliteSessionStore(db_path)).get_session(session.id)
    persisted_gate = reloaded.nodes["plan"].latest_gate()

    assert persisted_gate is not None
    assert persisted_gate.id == gate.id == result.id
    assert persisted_gate.result == result
    assert "id" not in persisted_gate.result.model_dump(mode="json")


async def test_sqlite_round_trip_preserves_session_transition_evidence(
    tmp_path,
) -> None:
    db_path = tmp_path / "session-transition.sqlite"
    service = SessionService(SqliteSessionStore(db_path))
    session = await service.create_session(
        WorkflowBlueprint(
            name="sqlite-session-transition",
            nodes=(
                WorkflowNodeSpec(
                    key="plan",
                    role="planner",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    registry = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    )
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())
    execution = await plane.open_node_execution(
        session.id,
        "plan",
        harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-sqlite-session-transition",
    )
    report = AgentReport(
        node_key="plan",
        agent_id="planner",
        harness_id="test-harness",
        execution_id=execution.id,
        trace_id="trace-sqlite-session-transition",
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session.id,
        node_key="plan",
        execution_id=execution.id,
        trace_id="trace-sqlite-session-transition",
        harness_id="test-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="plan",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    await plane.consume_execution_outcome(session.id, outcome)
    running = await service.get_session(session.id)
    attempt = running.nodes["plan"].latest_attempt()
    assert attempt is not None
    assert attempt.admitted_outcome_digest is not None
    assert attempt.committed_gate_result is not None
    assert attempt.transition_authorizations
    proposal = SessionTransitionProposal(
        session_id=session.id,
        kind=SessionTransitionKind.COMPLETE,
        workflow_version=running.workflow_version,
        workflow_digest=running.workflow_digest,
        committed_nodes=(
            CommittedNodeTransitionRef(
                node_key="plan",
                execution_id=attempt.id,
                outcome_digest=attempt.admitted_outcome_digest,
                gate_result_id=attempt.committed_gate_result.id,
                transition_authorization_digest=(
                    attempt.transition_authorizations[-1].digest
                ),
            ),
        ),
        result_nodes=("plan",),
    )
    await plane.consume_session_transition_proposal(session.id, proposal)

    reloaded = await SessionService(SqliteSessionStore(db_path)).get_session(
        session.id
    )
    commit = reloaded.committed_session_transition
    assert reloaded.status is SessionStatus.COMPLETED
    assert reloaded.summary_output == {"plan": attempt.output}
    assert commit is not None
    assert commit.proposal == proposal
    assert commit.gate_result.id == commit.authorization.gate_result_id
    assert commit.authorization.scope is TransitionAuthorizationScope.SESSION
    assert commit.authorization.proposal_digest == proposal.canonical_digest()
