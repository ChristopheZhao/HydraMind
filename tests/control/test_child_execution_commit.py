"""S4 WP2 contract tests for child Harness outcome -> GateResult -> Control commit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    ControlPlane,
    EffectRequestScope,
    EffectRequestStatus,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    InMemorySessionStore,
    ProposedStateTransition,
    ProposedTransitionKind,
    SessionService,
    SqliteSessionStore,
    ToolCallEvidence,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.interaction_state import TurnStatus
from hydramind.control.states import SessionOrchestration, ToolExecutionStatus
from hydramind.gating import GateRegistry

NODE_KEY = "collaborate"
HARNESS_ID = "HydraMindExecutionHarness"
CHILD_TRACE_ID = "trace-parent:child:0:writer"
CHILD_LEASE_TOKEN = "turn-lease-wp2"


# WP4d (G-02): the interaction kind is derived from the admitted node, so a
# "team" admission needs a team node whose ``mas_team`` the labels restate.
_TEAM_NODE_CONFIG: dict[str, Any] = {
    "execution_mode": "team",
    "mas_team": {
        "id": "team-a",
        "members": [{"id": "writer", "role": "writer"}],
        "protocol": {"topology": "pipeline"},
    },
}


def _blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="s4-child-commit",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role="coordinator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=_TEAM_NODE_CONFIG,
            ),
        ),
    )


async def _control(
    store: InMemorySessionStore | None = None,
) -> tuple[ControlPlane, SessionService, str, str]:
    service = SessionService(store or InMemorySessionStore())
    gate_fn = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()
    control = ControlPlane(service, gate_fn=gate_fn)
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, NODE_KEY)
    parent = await service.start_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-parent",
    )
    return control, service, session.id, parent.id


async def _admission_kwargs(
    service: SessionService, session_id: str, parent_execution_id: str,
) -> dict[str, Any]:
    session = await service.get_session(session_id)
    assignment_id = session.nodes[NODE_KEY].assignment_id
    assert assignment_id is not None
    return {
        "interaction_id": durable_interaction_id(session_id, NODE_KEY, assignment_id),
        "node_key": NODE_KEY,
        "execution_id": parent_execution_id,
        "interaction_kind": "team",
        "turn_index": 0,
        "actor_id": "writer",
        "request_payload": {
            "role": "writer",
            "instructions": "write",
            "tools": [],
            "parent_context": {
                "seed_messages": [{"role": "user", "content": "work"}],
                "metadata": {"team_id": "team-a", "member_id": "writer"},
            },
        },
        "harness_id": HARNESS_ID,
        "trace_id": CHILD_TRACE_ID,
        "lease_owner": parent_execution_id,
        "lease_token": CHILD_LEASE_TOKEN,
        "lease_ttl_seconds": 120,
        "team_id": "team-a",
        "protocol_mode": "team",
        "topology": "pipeline",
        "member_ids": ("writer",),
    }


def _outcome(*, session_id: str, child_execution_id: str) -> ExecutionEpisodeOutcome:
    report = AgentReport(
        node_key=NODE_KEY,
        agent_id="writer",
        harness_id=HARNESS_ID,
        execution_id=child_execution_id,
        trace_id=CHILD_TRACE_ID,
        lease_token=CHILD_LEASE_TOKEN,
        output={"text": "child result"},
    )
    return ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key=NODE_KEY,
        execution_id=child_execution_id,
        trace_id=CHILD_TRACE_ID,
        harness_id=HARNESS_ID,
        lease_token=CHILD_LEASE_TOKEN,
        report=report,
        failure=FailureCategory.NONE,
        final_result="child result",
        trace_event_refs=(f"{CHILD_TRACE_ID}:episode:{HARNESS_ID}",),
        proposed_transitions=(
            ProposedStateTransition(
                node_key=NODE_KEY,
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )


@pytest.mark.asyncio
async def test_child_outcome_gate_and_message_commit_atomically() -> None:
    control, service, session_id, parent_execution_id = await _control()
    admitted = await control.admit_child_execution(
        session_id,
        **(await _admission_kwargs(service, session_id, parent_execution_id)),
    )
    turn = admitted.turn_by_index(0)
    assert turn is not None
    assert turn.attempt_id is not None

    committed = await control.consume_child_execution_outcome(
        session_id,
        interaction_id=admitted.id,
        turn_index=0,
        outcome=_outcome(
            session_id=session_id,
            child_execution_id=turn.attempt_id,
        ),
    )

    assert committed.status is TurnStatus.COMPLETED
    assert committed.admitted_outcome is not None
    assert committed.admitted_outcome_digest == committed.admitted_outcome.canonical_digest()
    assert committed.committed_gate_result is not None
    stored = await service.get_session(session_id)
    interaction = stored.durable_interactions[admitted.id]
    assert interaction.turn_by_index(0) == committed
    assert [(message.turn_index, message.sender, message.content) for message in interaction.messages] == [
        (0, "writer", "child result")
    ]
    assert stored.nodes[NODE_KEY].status.value == "running"


@pytest.mark.asyncio
async def test_child_outcome_wrong_harness_is_zero_pollution() -> None:
    control, service, session_id, parent_execution_id = await _control()
    admitted = await control.admit_child_execution(
        session_id,
        **(await _admission_kwargs(service, session_id, parent_execution_id)),
    )
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    before = (await service.get_session(session_id)).model_dump(mode="json")
    outcome = _outcome(
        session_id=session_id,
        child_execution_id=turn.attempt_id,
    ).model_copy(update={"harness_id": "UnknownHarness"})

    with pytest.raises(RuntimeError, match="harness"):
        await control.consume_child_execution_outcome(
            session_id,
            interaction_id=admitted.id,
            turn_index=0,
            outcome=outcome,
        )

    assert (await service.get_session(session_id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_child_commit_store_failure_has_no_partial_completion() -> None:
    store = InMemorySessionStore()
    control, service, session_id, parent_execution_id = await _control(store)
    admitted = await control.admit_child_execution(
        session_id,
        **(await _admission_kwargs(service, session_id, parent_execution_id)),
    )
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    before = (await service.get_session(session_id)).model_dump(mode="json")

    async def fail_put(*_: object, **__: object) -> None:
        raise RuntimeError("injected child commit failure")

    store.put = fail_put  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="injected child commit failure"):
        await control.consume_child_execution_outcome(
            session_id,
            interaction_id=admitted.id,
            turn_index=0,
            outcome=_outcome(
                session_id=session_id,
                child_execution_id=turn.attempt_id,
            ),
        )

    assert (await service.get_session(session_id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_child_tool_effect_reuses_parent_control_ledger() -> None:
    control, service, session_id, parent_execution_id = await _control()
    admitted = await control.admit_child_execution(
        session_id,
        **(await _admission_kwargs(service, session_id, parent_execution_id)),
    )
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    request = await control.prepare_effect_request(
        session_id,
        turn.attempt_id,
        tool_call_id="call-child",
        tool_name="artifact.write",
        round_no=1,
        arguments={"path": "result.txt"},
        effect_scope=EffectRequestScope(
            risk_class="local",
            side_effect_class="artifact_write",
            idempotency_scope="child-turn",
        ),
        trace_id=CHILD_TRACE_ID,
    )
    await control.mark_effect_request_dispatched(
        session_id,
        request.request_id,
        execution_id=turn.attempt_id,
        tool_call_id="call-child",
        intent_digest=request.intent_digest,
        metadata={"intent_digest": request.intent_digest},
    )
    await control.complete_effect_request(
        session_id,
        request.request_id,
        execution_id=turn.attempt_id,
        tool_call_id="call-child",
        intent_digest=request.intent_digest,
        is_error=False,
        result_content="ok",
    )
    outcome = _outcome(
        session_id=session_id,
        child_execution_id=turn.attempt_id,
    ).model_copy(
        update={
            "tool_evidence": (
                ToolCallEvidence(
                    tool_call_id="call-child",
                    tool_name="artifact.write",
                    round_no=1,
                    effect_request_id=request.request_id,
                ),
            ),
        }
    )

    committed = await control.consume_child_execution_outcome(
        session_id,
        interaction_id=admitted.id,
        turn_index=0,
        outcome=outcome,
    )

    assert committed.status is TurnStatus.COMPLETED
    stored = await service.get_session(session_id)
    parent = stored.nodes[NODE_KEY].latest_attempt()
    assert parent is not None
    assert [item.execution_id for item in parent.tool_executions] == [turn.attempt_id]
    assert stored.effect_requests[request.request_id].execution_id == turn.attempt_id


@pytest.mark.asyncio
async def test_expired_child_turn_marks_dispatched_effect_unknown_atomically() -> None:
    control, service, session_id, parent_execution_id = await _control()
    kwargs = (await _admission_kwargs(service, session_id, parent_execution_id))
    kwargs["lease_ttl_seconds"] = 1
    admitted = await control.admit_child_execution(session_id, **kwargs)
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    request = await control.prepare_effect_request(
        session_id,
        turn.attempt_id,
        tool_call_id="call-crashed-child",
        tool_name="artifact.write",
        round_no=1,
        arguments={"path": "result.txt"},
        effect_scope=EffectRequestScope(
            risk_class="local",
            side_effect_class="artifact_write",
            idempotency_scope="child-turn",
        ),
        trace_id=CHILD_TRACE_ID,
    )
    await control.mark_effect_request_dispatched(
        session_id,
        request.request_id,
        execution_id=turn.attempt_id,
        tool_call_id="call-crashed-child",
        intent_digest=request.intent_digest,
        metadata={"intent_digest": request.intent_digest},
    )

    recovered = await service.recover_expired_turn_leases(
        session_id,
        as_of=datetime.now(UTC) + timedelta(seconds=5),
    )

    assert [item.turn_index for item in recovered] == [0]
    stored = await service.get_session(session_id)
    recovered_turn = stored.durable_interactions[admitted.id].turn_by_index(0)
    assert recovered_turn is not None
    assert recovered_turn.status is TurnStatus.PENDING
    assert stored.effect_requests[request.request_id].status is EffectRequestStatus.UNKNOWN
    parent = stored.nodes[NODE_KEY].latest_attempt()
    assert parent is not None
    tool = next(
        item
        for item in parent.tool_executions
        if item.effect_request_id == request.request_id
    )
    assert tool.execution_id == turn.attempt_id
    assert tool.status is ToolExecutionStatus.UNKNOWN


@pytest.mark.asyncio
async def test_fresh_parent_reuses_complete_committed_child_without_rebinding() -> None:
    service = SessionService(InMemorySessionStore())
    gate_fn = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()
    control = ControlPlane(service, gate_fn=gate_fn)
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, NODE_KEY)
    old_parent = await service.start_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-parent-old",
    )
    await service.grant_execution_lease(
        session.id,
        NODE_KEY,
        old_parent.id,
        owner="worker-old",
        ttl_seconds=1,
    )
    kwargs = (await _admission_kwargs(service, session.id, old_parent.id))
    admitted = await control.admit_child_execution(session.id, **kwargs)
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    committed = await control.consume_child_execution_outcome(
        session.id,
        interaction_id=admitted.id,
        turn_index=0,
        outcome=_outcome(
            session_id=session.id,
            child_execution_id=turn.attempt_id,
        ),
    )

    await service.recover_expired_node_executions(
        session.id,
        as_of=datetime.now(UTC) + timedelta(seconds=5),
    )
    await service.start_node(session.id, NODE_KEY)
    fresh_parent = await service.start_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-parent-fresh",
    )
    replay_kwargs = (await _admission_kwargs(service, session.id, fresh_parent.id))
    replay_kwargs["trace_id"] = "trace-parent-fresh:child:0:writer"

    reused = await control.admit_child_execution(session.id, **replay_kwargs)

    assert reused.turn_by_index(0) == committed
    assert reused.turn_by_index(0).parent_execution_id == old_parent.id  # type: ignore[union-attr]
    assert reused.turn_by_index(0).turn_lease_token is None  # type: ignore[union-attr]

    conflicting = {
        **replay_kwargs,
        "request_payload": {
            **replay_kwargs["request_payload"],
            "instructions": "changed after child commit",
        },
    }
    before = (await service.get_session(session.id)).model_dump(mode="json")
    with pytest.raises(RuntimeError, match="request_digest"):
        await control.admit_child_execution(session.id, **conflicting)
    assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing_authority",
    ["outcome", "digest", "gate", "message"],
)
async def test_fresh_parent_rejects_incomplete_committed_child_before_effect(
    missing_authority: str,
) -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    gate_fn = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()
    control = ControlPlane(service, gate_fn=gate_fn)
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, NODE_KEY)
    old_parent = await service.start_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-parent-old",
    )
    await service.grant_execution_lease(
        session.id,
        NODE_KEY,
        old_parent.id,
        owner="worker-old",
        ttl_seconds=1,
    )
    kwargs = (await _admission_kwargs(service, session.id, old_parent.id))
    admitted = await control.admit_child_execution(session.id, **kwargs)
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    await control.consume_child_execution_outcome(
        session.id,
        interaction_id=admitted.id,
        turn_index=0,
        outcome=_outcome(
            session_id=session.id,
            child_execution_id=turn.attempt_id,
        ),
    )
    corrupted = await service.get_session(session.id)
    interaction = corrupted.durable_interactions[admitted.id]
    if missing_authority == "message":
        replacement = interaction.model_copy(update={"messages": ()})
    else:
        committed_turn = interaction.turn_by_index(0)
        assert committed_turn is not None
        field = {
            "outcome": "admitted_outcome",
            "digest": "admitted_outcome_digest",
            "gate": "committed_gate_result",
        }[missing_authority]
        broken_turn = committed_turn.model_copy(update={field: None})
        replacement = interaction.model_copy(update={"turns": (broken_turn,)})
    corrupted.durable_interactions[admitted.id] = replacement
    await store.put(corrupted)

    await service.recover_expired_node_executions(
        session.id,
        as_of=datetime.now(UTC) + timedelta(seconds=5),
    )
    await service.start_node(session.id, NODE_KEY)
    fresh_parent = await service.start_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-parent-fresh",
    )
    replay_kwargs = (await _admission_kwargs(service, session.id, fresh_parent.id))
    replay_kwargs["trace_id"] = "trace-parent-fresh:child:0:writer"
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(RuntimeError, match="committed child"):
        await control.admit_child_execution(session.id, **replay_kwargs)

    assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_expired_child_effect_unknown_survives_sqlite_reload(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "child-effect-recovery.db"
    control, service, session_id, parent_execution_id = await _control(
        SqliteSessionStore(store_path)
    )
    kwargs = (await _admission_kwargs(service, session_id, parent_execution_id))
    kwargs["lease_ttl_seconds"] = 1
    admitted = await control.admit_child_execution(session_id, **kwargs)
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    request = await control.prepare_effect_request(
        session_id,
        turn.attempt_id,
        tool_call_id="call-sqlite-crashed-child",
        tool_name="artifact.write",
        round_no=1,
        arguments={"path": "result.txt"},
        effect_scope=EffectRequestScope(
            risk_class="local",
            side_effect_class="artifact_write",
            idempotency_scope="child-turn",
        ),
        trace_id=CHILD_TRACE_ID,
    )
    await control.mark_effect_request_dispatched(
        session_id,
        request.request_id,
        execution_id=turn.attempt_id,
        tool_call_id="call-sqlite-crashed-child",
        intent_digest=request.intent_digest,
        metadata={"intent_digest": request.intent_digest},
    )
    await service.recover_expired_turn_leases(
        session_id,
        as_of=datetime.now(UTC) + timedelta(seconds=5),
    )

    reopened = SessionService(SqliteSessionStore(store_path))
    stored = await reopened.get_session(session_id)

    assert stored.effect_requests[request.request_id].status is EffectRequestStatus.UNKNOWN
    recovered_turn = stored.durable_interactions[admitted.id].turn_by_index(0)
    assert recovered_turn is not None
    assert recovered_turn.status is TurnStatus.PENDING
    assert recovered_turn.turn_lease_token is None


@pytest.mark.asyncio
async def test_cancel_rejects_team_completion_after_child_commit() -> None:
    control, service, session_id, parent_execution_id = await _control()
    admitted = await control.admit_child_execution(
        session_id,
        **(await _admission_kwargs(service, session_id, parent_execution_id)),
    )
    turn = admitted.turn_by_index(0)
    assert turn is not None and turn.attempt_id is not None
    await control.consume_child_execution_outcome(
        session_id,
        interaction_id=admitted.id,
        turn_index=0,
        outcome=_outcome(
            session_id=session_id,
            child_execution_id=turn.attempt_id,
        ),
    )
    await service.cancel_session(session_id)
    before = (await service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(RuntimeError, match="cannot complete interaction while cancelled"):
        await control.commit_interaction_result(
            session_id,
            interaction_id=admitted.id,
            execution_id=parent_execution_id,
        )

    assert (await service.get_session(session_id)).model_dump(mode="json") == before
