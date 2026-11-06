"""S4 WP1 contract tests for Control-owned child execution admission."""

from __future__ import annotations

from typing import Any

import pytest

from hydramind.control import (
    ControlPlane,
    ExecutionLeaseMode,
    InMemorySessionStore,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.interaction_state import TurnStatus
from hydramind.control.states import SessionOrchestration

NODE_KEY = "collaborate"
INTERACTION_KIND = "team"
HARNESS_ID = "HydraMindExecutionHarness"
LEASE_TOKEN = "lease-s4-wp1"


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
        name="s4-child-admission",
        nodes=(WorkflowNodeSpec(key=NODE_KEY, role="coordinator", config=_TEAM_NODE_CONFIG),),
    )


async def _control(
    store: InMemorySessionStore | None = None,
) -> tuple[ControlPlane, SessionService, str, str]:
    service = SessionService(store or InMemorySessionStore())
    control = ControlPlane(service)
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    parent = await control.open_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-parent-wp1",
    )
    return control, service, session.id, parent.id


async def _admission_kwargs(
    service: SessionService,
    session_id: str,
    parent_execution_id: str,
) -> dict[str, Any]:
    session = await service.get_session(session_id)
    assignment_id = session.nodes[NODE_KEY].assignment_id
    assert assignment_id is not None
    return {
        "interaction_id": durable_interaction_id(session_id, NODE_KEY, assignment_id),
        "node_key": NODE_KEY,
        "execution_id": parent_execution_id,
        "interaction_kind": INTERACTION_KIND,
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
        "trace_id": "trace-child-wp1",
        "lease_owner": parent_execution_id,
        "lease_token": LEASE_TOKEN,
        "lease_ttl_seconds": 120,
        "team_id": "team-a",
        "protocol_mode": "team",
        "topology": "pipeline",
        "member_ids": ("writer",),
    }


@pytest.mark.asyncio
async def test_child_admission_persists_interaction_turn_attempt_and_lease_once() -> None:
    control, service, session_id, parent_execution_id = await _control()

    admitted = await control.admit_child_execution(
        session_id,
        **(await _admission_kwargs(service, session_id, parent_execution_id)),
    )

    assert admitted.interaction_kind == INTERACTION_KIND
    assert admitted.execution_id == parent_execution_id
    turn = admitted.turn_by_index(0)
    assert turn is not None
    assert turn.status is TurnStatus.PENDING
    assert turn.agent_id == "writer"
    assert turn.parent_execution_id == parent_execution_id
    assert turn.attempt_id
    assert turn.harness_id == HARNESS_ID
    assert turn.request_digest
    assert turn.turn_lease_owner == parent_execution_id
    assert turn.turn_lease_token == LEASE_TOKEN
    assert turn.turn_lease_expires_at is not None

    stored = await service.get_session(session_id)
    assert stored.durable_interactions[admitted.id] == admitted


@pytest.mark.asyncio
async def test_same_child_admission_is_idempotent_without_version_bump() -> None:
    control, service, session_id, parent_execution_id = await _control()
    kwargs = (await _admission_kwargs(service, session_id, parent_execution_id))

    first = await control.admit_child_execution(session_id, **kwargs)
    session_after_first = await service.get_session(session_id)
    second = await control.admit_child_execution(session_id, **kwargs)
    session_after_second = await service.get_session(session_id)

    assert second == first
    assert session_after_second.version == session_after_first.version
    assert len(second.turns) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changed_field", "changed_value", "expected_error"),
    [
        ("execution_id", "exec-other", "parent execution"),
        ("actor_id", "reviewer", "child execution admission conflict"),
        (
            "harness_id",
            "UnknownHarness",
            "child execution admission conflict",
        ),
        (
            "request_payload",
            {
                "role": "writer",
                "instructions": "different",
                "tools": [],
                "parent_context": None,
            },
            "child execution admission conflict",
        ),
    ],
)
async def test_conflicting_child_admission_is_zero_pollution(
    changed_field: str,
    changed_value: object,
    expected_error: str,
) -> None:
    control, service, session_id, parent_execution_id = await _control()
    kwargs = (await _admission_kwargs(service, session_id, parent_execution_id))
    await control.admit_child_execution(session_id, **kwargs)
    before = (await service.get_session(session_id)).model_dump(mode="json")
    conflicting = {**kwargs, changed_field: changed_value}

    with pytest.raises(RuntimeError, match=expected_error):
        await control.admit_child_execution(session_id, **conflicting)

    after = (await service.get_session(session_id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
async def test_failed_child_admission_store_write_has_zero_pollution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemorySessionStore()
    control, service, session_id, parent_execution_id = await _control(store)

    async def fail_put(*_: object, **__: object) -> None:
        raise RuntimeError("injected admission failure")

    monkeypatch.setattr(store, "put", fail_put)
    with pytest.raises(RuntimeError, match="injected admission failure"):
        await control.admit_child_execution(
            session_id,
            **(await _admission_kwargs(service, session_id, parent_execution_id)),
        )

    stored = await service.get_session(session_id)
    assert stored.durable_interactions == {}


@pytest.mark.asyncio
async def test_cancelled_session_rejects_new_child_admission() -> None:
    control, service, session_id, parent_execution_id = await _control()
    await service.cancel_session(session_id)

    with pytest.raises(RuntimeError, match="cannot admit child execution"):
        await control.admit_child_execution(
            session_id,
            **(await _admission_kwargs(service, session_id, parent_execution_id)),
        )

    stored = await service.get_session(session_id)
    assert stored.durable_interactions == {}
