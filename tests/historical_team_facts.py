"""Explicit pre-retirement store fixtures; never authorize or invoke old work."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from hydramind.control import ExecutionLeaseMode, NodeAttempt, NodeState, RuntimeSession
from hydramind.control.episode_checks import node_spec_digest
from hydramind.control.interaction_state import (
    DurableInteraction,
    DurableTurn,
    InteractionStatus,
    canonical_child_request_digest,
)
from hydramind.control.states import NodeStatus, SessionOrchestration, SessionStatus
from hydramind.control.workflow_contract import workflow_blueprint_digest


async def load_historical_parent(
    store: Any, blueprint: Any, *, harness_id: str, trace_id: str = "trace-parent",
) -> tuple[RuntimeSession, NodeAttempt]:
    """Load a parent that was admitted before autonomous TEAM retirement."""

    assert len(blueprint.nodes) == 1
    spec = blueprint.nodes[0]
    assignment_id = "historical-assignment"
    parent = NodeAttempt(
        node_key=spec.key, assignment_id=assignment_id,
        node_spec_digest=node_spec_digest(spec), harness_id=harness_id,
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id=trace_id,
    )
    session = RuntimeSession(
        orchestration=SessionOrchestration.DECLARED,
        workflow_name=blueprint.name, workflow_version=blueprint.version,
        workflow_blueprint=blueprint, workflow_digest=workflow_blueprint_digest(blueprint),
        status=SessionStatus.RUNNING,
        nodes={spec.key: NodeState(key=spec.key, assignment_id=assignment_id,
                                  status=NodeStatus.RUNNING, attempts=[parent])},
        metadata={"test_fixture_source": "pre-M2-main-authority admitted parent"},
    )
    await store.put(session)
    return session, parent


async def load_historical_pending_claim(service: Any, session_id: str, **kwargs: Any) -> DurableInteraction:
    """Load a pre-retirement dispatched claim for a late return, with no new effect."""

    session = await service.get_session(session_id)
    parent = next(item for item in session.nodes[kwargs["node_key"]].attempts
                  if item.id == kwargs["execution_id"])
    interaction_id = kwargs["interaction_id"]
    now = datetime.now(UTC)
    interaction = session.durable_interactions.get(interaction_id)
    if interaction is None:
        interaction = DurableInteraction(
            id=interaction_id, session_id=session.id, node_key=kwargs["node_key"],
            execution_id=parent.id, assignment_id=parent.assignment_id,
            interaction_kind=kwargs["interaction_kind"], team_id=kwargs.get("team_id"),
            protocol_mode=kwargs.get("protocol_mode"), topology=kwargs.get("topology"),
            member_ids=kwargs.get("member_ids", ()), workspace_id=kwargs.get("workspace_id"),
            status=InteractionStatus.RUNNING, version=1,
        )
    assert interaction.turn_by_index(kwargs["turn_index"]) is None
    turn = DurableTurn(
        id=f"turn-{interaction_id}-{kwargs['turn_index']}", interaction_id=interaction_id,
        turn_index=kwargs["turn_index"], agent_id=kwargs["actor_id"],
        attempt_id=f"attempt-{interaction_id}-{kwargs['turn_index']}-{parent.id}",
        parent_execution_id=parent.id, harness_id=kwargs["harness_id"], trace_id=kwargs["trace_id"],
        request_digest=canonical_child_request_digest(kwargs["request_payload"]),
        turn_lease_token=kwargs.get("lease_token") or f"historical-lease-{kwargs['turn_index']}",
        turn_lease_owner=kwargs["lease_owner"], last_heartbeat_at=now,
        turn_lease_expires_at=now + timedelta(seconds=kwargs.get("lease_ttl_seconds", 120)),
    )
    interaction = interaction.model_copy(update={
        "turns": (*interaction.turns, turn), "version": interaction.version + 2,
    })
    session.durable_interactions[interaction_id] = interaction
    await service._sessions.put(session)
    return interaction
