"""Historical late-return facts stay strict; declared teams retain real new admission."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    ExecutionLeaseMode,
    InMemorySessionStore,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
    durable_interaction_id,
)
from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.interaction_state import (
    CoordinationAssignment,
    CoordinationConclusion,
    CoordinationDecision,
    DurableCoordinationDecision,
    DurableInteraction,
    DurableInteractionKind,
    DurableTurn,
    InteractionStatus,
    TurnStatus,
    coordination_decision_digest,
    coordination_decision_id,
    durable_message_id,
    parse_coordination_decision,
    protocol_facts,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.gating import GateRegistry
from hydramind.mas import (
    ORCHESTRATOR_ACTOR_ID,
    AgentSpec,
    CollaborationProtocol,
    CoordinatorOutcome,
    TeamSpec,
)
from hydramind.mas.protocol_semantics import enabled_slots
from tests.control.test_child_execution_commit import (
    HARNESS_ID,
    NODE_KEY,
    _admission_kwargs,
    _outcome,
)
from tests.historical_team_facts import load_historical_parent, load_historical_pending_claim

LEAD = ORCHESTRATOR_ACTOR_ID
WRITER = "writer"
REVIEWER = "reviewer"
MEMBERS = (WRITER, REVIEWER)


def assign(target: str, instruction: str = "do the delegated part", **extra: Any) -> str:
    return json.dumps(
        {"assignment": {"target": target, "instruction": instruction, **extra}},
        sort_keys=True,
    )


def conclude(summary: str = "the hub concluded") -> str:
    return json.dumps({"conclude": {"summary": summary}}, sort_keys=True)


def hub_team(
    *, mode: str = "team", topology: str = "autonomous", members: tuple[str, ...] = MEMBERS
) -> TeamSpec:
    if topology != "autonomous":
        protocol = CollaborationProtocol(mode="team", topology=topology, aggregation="collect")
    elif mode == "delegation":
        # Retired label (PLAN-001 WP2b, D1-a): built only to prove it is rejected.
        protocol = CollaborationProtocol(mode="delegation", aggregation="collect")
    else:
        protocol = CollaborationProtocol(
            orchestration="autonomous",
            mode="team",
            topology="broadcast",
            aggregation="coordinator_summary",
        )
    return TeamSpec(
        id="hub-team",
        members=tuple(AgentSpec(id=member, role=member) for member in members),
        protocol=protocol,
    )


@dataclass
class Hub:
    control: ControlPlane
    service: SessionService
    store: Any
    session_id: str
    parent_id: str
    interaction_id: str
    team: TeamSpec

    async def interaction(self) -> DurableInteraction:
        stored = await self.control.get_durable_interaction(self.session_id, self.interaction_id)
        assert stored is not None
        return stored

    async def snapshot(self) -> dict[str, Any]:
        return (await self.service.get_session(self.session_id)).model_dump(mode="json")


def hub_blueprint(team: TeamSpec) -> WorkflowBlueprint:
    # The node's role doubles as the orchestrator's role on its team turns
    # (ADR-0013); ``LEAD`` is that role so a hub turn's report identity matches.
    return WorkflowBlueprint(
        name="p001-wp2a",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role=LEAD,
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "team", "mas_team": team.model_dump(mode="json")},
            ),
        ),
    )


async def load_historical_hub(
    store: Any = None, *, team: TeamSpec | None = None, revise_to: TeamSpec | None = None
) -> Hub:
    """Load retired hub history; declared fixtures still use ordinary admission."""

    store = store or InMemorySessionStore()
    service = SessionService(store)
    gate_fn = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()
    control = ControlPlane(service, gate_fn=gate_fn)
    team = team or hub_team()
    if team.protocol.orchestration == "autonomous":
        # A retired workflow is loaded as history, never admitted or executed anew.
        if revise_to is not None:
            team = revise_to
        session, parent = await load_historical_parent(
            store, hub_blueprint(team), harness_id=HARNESS_ID,
        )
    else:
        session = await service.create_session(hub_blueprint(team), orchestration=SessionOrchestration.DECLARED)
        if revise_to is not None:
            await control.apply_workflow_revision(
                session.id, WorkflowRevision(expected_base_digest=session.workflow_digest,
                    revised_blueprint=hub_blueprint(revise_to), reason="add a sub-agent"),
            )
            team = revise_to
        await service.mark_session_running(session.id)
        await service.start_node(session.id, NODE_KEY)
        parent = await service.start_node_execution(
            session.id, NODE_KEY, harness_id=HARNESS_ID,
            lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="trace-parent",
        )
    return Hub(
        control=control,
        service=service,
        store=store,
        session_id=session.id,
        parent_id=parent.id,
        interaction_id=durable_interaction_id(session.id, NODE_KEY, parent.assignment_id),
        team=team,
    )


def _trace(turn_index: int, actor: str) -> str:
    return f"trace-parent:child:{turn_index}:{actor}"


async def admit(
    hub: Hub,
    turn_index: int,
    actor: str,
    *,
    topology: str | None = None,
    interaction_kind: DurableInteractionKind = "team",
    team_labels: bool = True,
) -> DurableTurn:
    kwargs = (await _admission_kwargs(hub.service, hub.session_id, hub.parent_id))
    kwargs.update(
        turn_index=turn_index,
        actor_id=actor,
        trace_id=_trace(turn_index, actor),
        interaction_kind=interaction_kind,
        protocol_mode=hub.team.protocol.mode.value if team_labels else None,
        topology=(
            (hub.team.protocol.topology.value if topology is None else topology)
            if team_labels
            else None
        ),
        member_ids=tuple(member.id for member in hub.team.members) if team_labels else (),
        team_id=hub.team.id if team_labels else None,
    )
    kwargs["request_payload"]["role"] = actor
    kwargs["request_payload"]["parent_context"]["metadata"]["member_id"] = actor
    interaction = await hub.control.admit_child_execution(hub.session_id, **kwargs)
    turn = interaction.turn_by_index(turn_index)
    assert turn is not None and turn.attempt_id is not None
    return turn


async def historical_claim(
    hub: Hub,
    turn_index: int,
    actor: str,
    *,
    topology: str | None = None,
    interaction_kind: DurableInteractionKind = "team",
    team_labels: bool = True,
) -> DurableTurn:
    kwargs = (await _admission_kwargs(hub.service, hub.session_id, hub.parent_id))
    kwargs.update(
        turn_index=turn_index,
        actor_id=actor,
        trace_id=_trace(turn_index, actor),
        interaction_kind=interaction_kind,
        protocol_mode=hub.team.protocol.mode.value if team_labels else None,
        topology=(
            (hub.team.protocol.topology.value if topology is None else topology)
            if team_labels
            else None
        ),
        member_ids=tuple(member.id for member in hub.team.members) if team_labels else (),
        team_id=hub.team.id if team_labels else None,
    )
    kwargs["request_payload"]["role"] = actor
    kwargs["request_payload"]["parent_context"]["metadata"]["member_id"] = actor
    interaction = await load_historical_pending_claim(hub.service, hub.session_id, **kwargs)
    turn = interaction.turn_by_index(turn_index)
    assert turn is not None and turn.attempt_id is not None
    return turn


def outcome_for(hub: Hub, turn: DurableTurn, content: str) -> ExecutionEpisodeOutcome:
    assert turn.attempt_id is not None
    base = _outcome(session_id=hub.session_id, child_execution_id=turn.attempt_id)
    trace = _trace(turn.turn_index, turn.agent_id)
    return base.model_copy(
        update={
            "trace_id": trace,
            "final_result": content,
            "report": base.report.model_copy(
                update={"agent_id": turn.agent_id, "trace_id": trace, "output": {"text": content}}
            ),
        }
    )


async def commit(
    hub: Hub,
    turn: DurableTurn,
    content: str,
    *,
    decision: CoordinationDecision | None | str = "auto",
) -> DurableTurn:
    resolved = parse_coordination_decision(content) if decision == "auto" else decision
    assert not isinstance(resolved, str)
    return await hub.control.consume_child_execution_outcome(
        hub.session_id,
        interaction_id=hub.interaction_id,
        turn_index=turn.turn_index,
        outcome=outcome_for(hub, turn, content),
        decision=resolved,
    )


async def act(hub: Hub, turn_index: int, actor: str, content: str) -> DurableTurn:
    claim = historical_claim if hub.team.protocol.orchestration == "autonomous" else admit
    return await commit(hub, await claim(hub, turn_index, actor), content)


async def complete(hub: Hub, summary: str | None) -> DurableInteraction:
    return await hub.control.commit_interaction_result(
        hub.session_id,
        interaction_id=hub.interaction_id,
        execution_id=hub.parent_id,
        coordinator=None if summary is None else CoordinatorOutcome(summary=summary),
    )


# --- projection -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (assign(WRITER), CoordinationAssignment(target=WRITER, instruction="do the delegated part")),
        (
            assign(WRITER, expected_output="a list", context_refs=["m1", "m2"]),
            CoordinationAssignment(
                target=WRITER,
                instruction="do the delegated part",
                expected_output="a list",
                context_refs=("m1", "m2"),
            ),
        ),
        (conclude("done"), CoordinationConclusion(summary="done")),
        ("  " + conclude("done") + "\n", CoordinationConclusion(summary="done")),
        ("", None),
        ("please have someone look at this", None),
        ('{"assignment": {"target": "writer"}}', None),
        ('{"assignment": {"instruction": "x"}}', None),
        ('{"assignment": {"target": "", "instruction": "x"}}', None),
        ('{"assignment": {"target": "writer", "instruction": "x", "extra": 1}}', None),
        ('{"assignment": {"target": "writer", "instruction": "x", "context_refs": "m1"}}', None),
        ('{"assignment": {"target": "writer", "instruction": "x", "context_refs": ["m", "m"]}}', None),
        ('{"assignment": {"target": "writer", "instruction": "x"}, "conclude": {"summary": "s"}}', None),
        ('{"conclude": {"summary": 1}}', None),
        ('{"conclude": {}}', None),
        ('{"task": {"target": "writer"}}', None),
        ("[1, 2]", None),
    ],
)
def test_projection_parses_only_the_canonical_shape(
    content: str, expected: CoordinationDecision | None
) -> None:
    parsed = parse_coordination_decision(content)
    assert parsed == expected
    if expected is not None:
        assert coordination_decision_digest(parsed) == coordination_decision_digest(expected)


def test_digest_covers_the_whole_parsed_decision() -> None:
    base = CoordinationAssignment(target=WRITER, instruction="a")
    variants = (
        CoordinationAssignment(target=REVIEWER, instruction="a"),
        CoordinationAssignment(target=WRITER, instruction="b"),
        CoordinationAssignment(target=WRITER, instruction="a", expected_output="x"),
        CoordinationAssignment(target=WRITER, instruction="a", context_refs=("m1",)),
        CoordinationConclusion(summary="a"),
    )
    digests = {coordination_decision_digest(item) for item in (base, *variants)}
    assert len(digests) == len(variants) + 1


# --- atomic write ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_coordinator_turn_and_decision_are_one_write() -> None:
    hub = await load_historical_hub()
    turn = await historical_claim(hub, 0, LEAD)
    before = await hub.interaction()
    assert before.decisions == ()

    committed = await commit(hub, turn, assign(WRITER, expected_output="draft"))

    after = await hub.interaction()
    assert committed.status is TurnStatus.COMPLETED
    assert after.version == before.version + 1
    assert [message.sender for message in after.messages] == [LEAD]
    assert len(after.decisions) == 1
    fact = after.decisions[0]
    parsed = parse_coordination_decision(after.messages[0].content)
    assert parsed == CoordinationAssignment(
        target=WRITER, instruction="do the delegated part", expected_output="draft"
    )
    assert fact == DurableCoordinationDecision(
        id=coordination_decision_id(hub.interaction_id, 0),
        interaction_id=hub.interaction_id,
        producer_turn_index=0,
        producer_agent_id=LEAD,
        producer_outcome_digest=committed.admitted_outcome_digest or "",
        kind="assign",
        target_agent_id=WRITER,
        decision_digest=coordination_decision_digest(parsed),
        recorded_at=fact.recorded_at,
    )
    assert fact.producer_outcome_digest == committed.admitted_outcome_digest
    assert after.decisions[-1] == fact


@pytest.mark.asyncio
async def test_store_failure_leaves_neither_turn_nor_decision() -> None:
    store = InMemorySessionStore()
    hub = await load_historical_hub(store)
    turn = await historical_claim(hub, 0, LEAD)
    before = await hub.snapshot()
    original_put = store.put
    calls = {"n": 0}

    async def failing_put(session: Any) -> None:
        calls["n"] += 1
        raise OSError("store lost between turn and decision")

    store.put = failing_put  # type: ignore[method-assign]
    try:
        with pytest.raises(OSError):
            await commit(hub, turn, assign(WRITER))
    finally:
        store.put = original_put  # type: ignore[method-assign]

    assert calls["n"] == 1
    after = await hub.interaction()
    assert await hub.snapshot() == before
    assert after.turn_by_index(0) is not None
    assert after.turn_by_index(0).status is TurnStatus.PENDING  # type: ignore[union-attr]
    assert after.messages == () and after.decisions == ()

    # The very same commit succeeds once the store is back: no half state to reconcile.
    committed = await commit(hub, turn, assign(WRITER))
    assert committed.status is TurnStatus.COMPLETED
    assert len((await hub.interaction()).decisions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "decision", "reason"),
    [
        pytest.param(assign(WRITER), None, "no admissible", id="decision-omitted"),
        pytest.param("", None, "no admissible", id="empty-content"),
        pytest.param(
            "please have someone look at this",
            CoordinationAssignment(target=WRITER, instruction="x"),
            "no admissible",
            id="malformed-content-with-decision",
        ),
        pytest.param(
            assign(WRITER),
            CoordinationAssignment(target=REVIEWER, instruction="do the delegated part"),
            "does not match",
            id="target-recompute-mismatch",
        ),
        pytest.param(
            assign(WRITER),
            CoordinationAssignment(target=WRITER, instruction="something else"),
            "does not match",
            id="instruction-recompute-mismatch",
        ),
        pytest.param(
            assign(WRITER), CoordinationConclusion(summary="x"), "does not match", id="kind-mismatch"
        ),
        pytest.param(assign("worker_z"), "auto", "not a declared member", id="unknown-member"),
        pytest.param(assign(LEAD), "auto", "cannot assign itself", id="self-target"),
        pytest.param(
            '{"assignment": {"target": "writer"}}', "auto", "no admissible", id="instruction-missing"
        ),
        pytest.param(
            assign(WRITER, context_refs=["msg-nowhere"]),
            "auto",
            "context_ref",
            id="context-ref-not-committed",
        ),
    ],
)
async def test_invalid_or_mismatched_decision_is_rejected_with_zero_writes(
    content: str, decision: Any, reason: str
) -> None:
    hub = await load_historical_hub()
    turn = await historical_claim(hub, 0, LEAD)
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match=reason):
        await commit(hub, turn, content, decision=decision)

    assert await hub.snapshot() == before
    after = await hub.interaction()
    assert after.turn_by_index(0).status is TurnStatus.PENDING  # type: ignore[union-attr]
    assert after.messages == () and after.decisions == ()


@pytest.mark.asyncio
async def test_context_refs_must_name_committed_messages_of_this_interaction() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    await act(hub, 1, WRITER, "writer evidence")
    writer_message = f"msg-{hub.interaction_id}-1-{WRITER}"
    turn = await historical_claim(hub, 2, LEAD)
    committed = await commit(hub, turn, assign(REVIEWER, context_refs=[writer_message]))
    assert committed.status is TurnStatus.COMPLETED
    assert (await hub.interaction()).decisions[-1].target_agent_id == REVIEWER


# --- admission -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_admission_under_a_foreign_topology_label_is_rejected_before_any_effect() -> None:
    # Label binding survives on the retained mechanical path; the retired hub
    # is refused under either label before any new actor is authorized.
    hub = await load_historical_hub(team=hub_team(topology="pipeline"))
    before = await hub.snapshot()
    with pytest.raises(RuntimeError, match="interaction metadata conflicts with the admitted team"):
        await admit(hub, 0, WRITER, topology="broadcast")
    assert await hub.snapshot() == before
    assert await hub.control.get_durable_interaction(hub.session_id, hub.interaction_id) is None
    writer = await admit(hub, 0, WRITER)
    assert writer.status is TurnStatus.PENDING and writer.turn_lease_token is not None
    retired = await load_historical_hub()
    before = await retired.snapshot()
    for topology in ("pipeline", "broadcast"):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(retired, 0, WRITER, topology=topology)
        assert await retired.snapshot() == before



@pytest.mark.asyncio
async def test_interaction_kind_is_derived_from_the_admitted_node_never_from_the_label() -> None:
    hub = await load_historical_hub(team=hub_team(topology="pipeline"))
    before = await hub.snapshot()
    with pytest.raises(RuntimeError, match="single-agent child admission is retired"):
        await admit(hub, 0, WRITER, interaction_kind="subagent", team_labels=False)
    assert await hub.snapshot() == before
    assert await hub.control.get_durable_interaction(hub.session_id, hub.interaction_id) is None
    writer = await admit(hub, 0, WRITER)
    assert writer.status is TurnStatus.PENDING
    assert (await hub.interaction()).interaction_kind == "team"
    retired = await load_historical_hub()
    before = await retired.snapshot()
    for kind in ("subagent", "team"):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(retired, 0, WRITER, interaction_kind=kind, team_labels=False)
        assert await retired.snapshot() == before



@pytest.mark.asyncio
async def test_team_label_on_a_subagent_node_is_rejected_before_any_effect() -> None:
    # The mirror image of the G-02 probe: a plain sub-agent node cannot be
    # dressed up as a team by labels, and cannot revive the retired single-child path.
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(
        WorkflowBlueprint(
            name="p001-wp4d-subagent",
            nodes=(
                WorkflowNodeSpec(
                    key=NODE_KEY,
                    role=WRITER,
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config={"execution_mode": "subagent"},
                ),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    request_payload = {
        "agent": AgentSpec(id=WRITER, role=WRITER, instructions="write").model_dump(mode="json"),
        "messages": [{"role": "user", "content": "work", "name": WRITER}],
        "model_role": WRITER, "model_hint": "balanced", "max_tokens": None, "tools": [],
    }
    parent = await control.open_node_execution(
        session.id, NODE_KEY, harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.LEASED, trace_id="trace-parent",
        request_payload=request_payload, lease_owner="actual-agent-host",
    )
    kwargs = (await _admission_kwargs(service, session.id, parent.id))  # labels a pipeline team "team-a"
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(RuntimeError, match="reserved for declared TEAM"):
        await control.admit_child_execution(session.id, **kwargs)

    assert (await service.get_session(session.id)).model_dump(mode="json") == before
    kwargs.update(
        interaction_kind="subagent", team_id=None, protocol_mode=None, topology=None, member_ids=()
    )
    with pytest.raises(RuntimeError, match="reserved for declared TEAM"):
        await control.admit_child_execution(session.id, **kwargs)
    assert (await service.get_session(session.id)).model_dump(mode="json") == before
    assert (await service.get_session(session.id)).durable_interactions == {}


@pytest.mark.asyncio
async def test_declared_broadcast_rejects_the_reserved_orchestrator_id_before_any_effect() -> None:
    """G-03 (PLAN-20260809-001 WP4d): declared recipes are protocol-gated at admission.

    Reviewer probe (acceptance v3): a declared BROADCAST team admitted the
    reserved non-member id ``orchestrator`` at turn 0 and caught it only at
    completion. Now ``enabled_slots`` gates every recipe before any effect.
    """

    hub = await load_historical_hub(team=hub_team(topology="broadcast"))
    before = await hub.snapshot()

    with pytest.raises(
        RuntimeError,
        match="declared broadcast recipe enables reviewer, writer at turn 0, not 'orchestrator'",
    ):
        await admit(hub, 0, LEAD)

    assert await hub.snapshot() == before
    writer = await admit(hub, 0, WRITER)
    assert writer.status is TurnStatus.PENDING


@pytest.mark.asyncio
async def test_declared_broadcast_rejects_a_member_acting_twice_before_any_effect() -> None:
    # G-03 probe: BROADCAST admitted ``writer`` a second time after its committed turn.
    hub = await load_historical_hub(team=hub_team(topology="broadcast"))
    await act(hub, 0, WRITER, "writer says")
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match="enables reviewer at turn 1, not 'writer' at turn 1"):
        await admit(hub, 1, WRITER)

    assert await hub.snapshot() == before
    reviewer = await admit(hub, 1, REVIEWER)
    assert reviewer.agent_id == REVIEWER


@pytest.mark.asyncio
async def test_declared_pipeline_rejects_the_second_member_before_the_first() -> None:
    # G-03 probe: PIPELINE admitted ``reviewer`` before ``writer``.
    hub = await load_historical_hub(team=hub_team(topology="pipeline"))
    before = await hub.snapshot()

    with pytest.raises(
        RuntimeError, match="declared pipeline recipe enables writer at turn 0, not 'reviewer'"
    ):
        await admit(hub, 0, REVIEWER)

    assert await hub.snapshot() == before
    # The enabled member is still bound to the next store position.
    with pytest.raises(RuntimeError, match="not 'writer' at turn 1"):
        await admit(hub, 1, WRITER)
    assert await hub.snapshot() == before
    writer = await admit(hub, 0, WRITER)
    assert writer.agent_id == WRITER


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", [WRITER, REVIEWER])
async def test_worker_admission_without_decision_is_rejected_before_any_effect(
    actor: str,
) -> None:
    hub = await load_historical_hub()
    before = await hub.snapshot()
    for candidate in (actor, LEAD):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(hub, 0, candidate)
        assert await hub.snapshot() == before
    stored = await hub.control.get_durable_interaction(hub.session_id, hub.interaction_id)
    assert stored is None or stored.turns == ()



@pytest.mark.asyncio
async def test_worker_turn_can_never_carry_a_decision() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    writer = await historical_claim(hub, 1, WRITER)
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match="only the orchestrator turn"):
        await commit(hub, writer, conclude("worker tries to end it"))

    assert await hub.snapshot() == before
    committed = await commit(hub, writer, conclude("worker tries to end it"), decision=None)
    assert committed.status is TurnStatus.COMPLETED
    assert len((await hub.interaction()).decisions) == 1


@pytest.mark.asyncio
async def test_assign_consumption_is_derived_from_the_target_turn_never_stored() -> None:
    # The old fact decoder remains exact, but it no longer authorizes new work.
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    facts_before = (await hub.interaction()).decisions
    assert facts_before[0].target_agent_id == WRITER
    assert not hasattr(facts_before[0], "consumed")
    assert enabled_slots(hub.team.protocol, MEMBERS, protocol_facts(await hub.interaction())) == frozenset({WRITER})
    before = await hub.snapshot()
    for actor, index in ((REVIEWER, 1), (LEAD, 1), (WRITER, 2), (WRITER, 1)):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(hub, index, actor)
        assert await hub.snapshot() == before
    await act(hub, 1, WRITER, "writer evidence")
    assert (await hub.interaction()).decisions == facts_before
    assert enabled_slots(hub.team.protocol, MEMBERS, protocol_facts(await hub.interaction())) == frozenset({LEAD})
    before = await hub.snapshot()
    for actor, index in ((WRITER, 2), (REVIEWER, 2), (LEAD, 3), (LEAD, 2)):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(hub, index, actor)
        assert await hub.snapshot() == before
    assert (await hub.interaction()).decisions == facts_before



@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    ["foreign-interaction", "producer-digest", "decision-digest", "target-not-member", "producer-agent"],
)
async def test_tampered_stored_fact_is_rejected_before_the_worker_is_admitted(fault: str) -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    session = await hub.service.get_session(hub.session_id)
    interaction = session.durable_interactions[hub.interaction_id]
    updates = {
        "foreign-interaction": {"interaction_id": "interaction-foreign"},
        "producer-digest": {"producer_outcome_digest": "0" * 64},
        "decision-digest": {"decision_digest": "0" * 64},
        "target-not-member": {"target_agent_id": "worker_z"},
        "producer-agent": {"producer_agent_id": WRITER},
    }[fault]
    session.durable_interactions[hub.interaction_id] = interaction.model_copy(
        update={"decisions": (interaction.decisions[0].model_copy(update=updates),)}
    )
    await hub.store.put(session)
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match=r"coordination fact conflict|admits only"):
        await complete(hub, None)

    assert await hub.snapshot() == before
    assert len((await hub.interaction()).turns) == 1


@pytest.mark.asyncio
async def test_tampered_producer_message_is_rejected_before_the_worker_is_admitted() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    session = await hub.service.get_session(hub.session_id)
    interaction = session.durable_interactions[hub.interaction_id]
    session.durable_interactions[hub.interaction_id] = interaction.model_copy(
        update={"messages": (interaction.messages[0].model_copy(update={"content": assign(REVIEWER)}),)}
    )
    await hub.store.put(session)
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match="committed child message is incomplete"):
        await complete(hub, None)

    assert await hub.snapshot() == before


# --- completion ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_conclude_completes_and_admits_nobody() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    await act(hub, 1, WRITER, "writer evidence")
    await act(hub, 2, LEAD, conclude("writer evidence accepted"))
    facts = (await hub.interaction()).decisions
    assert [(fact.kind, fact.target_agent_id) for fact in facts] == [
        ("assign", WRITER),
        ("conclude", None),
    ]
    for actor in (LEAD, *MEMBERS):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(hub, 3, actor)

    before = await hub.snapshot()
    with pytest.raises(RuntimeError, match="conflicts with committed Agent output"):
        await complete(hub, "caller invented")
    with pytest.raises(RuntimeError, match="conflict"):
        await complete(hub, None)
    assert await hub.snapshot() == before

    completed = await complete(hub, "writer evidence accepted")
    assert completed.status is InteractionStatus.COMPLETED
    assert completed.outcome is not None and completed.outcome.coordinator is not None
    assert completed.outcome.coordinator.summary == "writer evidence accepted"
    # Only one of two roster members acted: membership is not the rule.
    assert {turn.agent_id for turn in completed.turns} == {LEAD, WRITER}
    assert await complete(hub, "writer evidence accepted") == completed


@pytest.mark.asyncio
async def test_first_round_conclude_completes_with_only_the_coordinator_acted() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, conclude("nothing to delegate"))
    completed = await complete(hub, "nothing to delegate")
    assert completed.status is InteractionStatus.COMPLETED
    assert [turn.agent_id for turn in completed.turns] == [LEAD]
    assert completed.outcome.coordinator.summary == "nothing to delegate"  # type: ignore[union-attr]


def test_orchestration_mode_is_stated_never_inferred() -> None:
    # ADR-0013 / WP4b: autonomous orchestration is an explicit field. It is not
    # inferred from the aggregation, and it does not tolerate the retired
    # collect-aggregation hub (item E) or a declared topology.
    with pytest.raises(ValueError, match="requires orchestration=autonomous"):
        CollaborationProtocol(aggregation="coordinator_summary")
    with pytest.raises(ValueError, match="requires aggregation=coordinator_summary"):
        CollaborationProtocol(orchestration="autonomous", aggregation="collect")
    with pytest.raises(ValueError, match="requires topology=broadcast"):
        CollaborationProtocol(
            orchestration="autonomous", topology="pipeline", aggregation="coordinator_summary"
        )
    assert CollaborationProtocol().orchestration == "declared"
    assert hub_team().protocol.orchestration == "autonomous"


@pytest.mark.asyncio
async def test_declared_team_never_becomes_autonomous_from_a_decision_shaped_output() -> None:
    # A declared recipe whose first member happens to emit an assignment: the
    # mode is read from the admitted spec, so no decision is accepted and the
    # roster member's turn commits as plain content.
    hub = await load_historical_hub(team=hub_team(topology="broadcast"))
    writer = await admit(hub, 0, WRITER)
    before = await hub.snapshot()
    with pytest.raises(RuntimeError, match="only the orchestrator turn of an autonomous"):
        await commit(hub, writer, assign(REVIEWER))
    assert await hub.snapshot() == before
    committed = await commit(hub, writer, assign(REVIEWER), decision=None)
    assert committed.status is TurnStatus.COMPLETED
    assert (await hub.interaction()).decisions == ()


@pytest.mark.asyncio
async def test_sub_agent_episode_cannot_spawn_or_assign() -> None:
    # ADR-0013 leaf rule: only the orchestrator's node execution admits a child.
    # A committed sub-agent turn's own attempt id, used as the requesting parent,
    # is rejected before any write — it can neither spawn nor assign.
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    writer = await act(hub, 1, WRITER, "writer evidence")
    assert writer.attempt_id is not None
    before = await hub.snapshot()
    kwargs = (await _admission_kwargs(hub.service, hub.session_id, writer.attempt_id))
    kwargs.update(
        turn_index=2,
        actor_id=REVIEWER,
        trace_id=_trace(2, REVIEWER),
        protocol_mode=hub.team.protocol.mode.value,
        topology=hub.team.protocol.topology.value,
        member_ids=MEMBERS,
        team_id=hub.team.id,
        lease_owner=writer.attempt_id,
    )
    with pytest.raises(RuntimeError, match=r"a sub-agent episode .* may not spawn or assign"):
        await hub.control.admit_child_execution(hub.session_id, **kwargs)
    assert await hub.snapshot() == before
    # The orchestrator's node execution still admits the next turn as usual.
    lead = await historical_claim(hub, 2, LEAD)
    assert lead.status is TurnStatus.PENDING


@pytest.mark.asyncio
async def test_new_sub_agent_enters_only_through_an_admitted_workflow_revision() -> None:
    # Roster rule (ADR-0013): an assign names only an admitted roster member. With
    # the roster [writer] the orchestrator cannot assign the reviewer (zero
    # writes); once an admitted workflow revision adds the reviewer to the node's
    # ``mas_team`` — the orchestrator's ``revise_plan`` path, which Control only
    # accepts before the node runs ("active node cannot be requeued") — the same
    # assign is admitted and the reviewer is enabled.
    narrow = await load_historical_hub(team=hub_team(members=(WRITER,)))
    lead = await historical_claim(narrow, 0, LEAD)
    before = await narrow.snapshot()
    with pytest.raises(RuntimeError, match="'reviewer' is not a declared member"):
        await commit(narrow, lead, assign(REVIEWER))
    assert await narrow.snapshot() == before

    before = await narrow.snapshot()
    with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
        await narrow.service.apply_workflow_revision(narrow.session_id, WorkflowRevision(
            expected_base_digest=before["workflow_digest"], revised_blueprint=hub_blueprint(hub_team()),
            reason="a new revision cannot reactivate the old hub",
        ))
    assert await narrow.snapshot() == before
    # A separately loaded pre-retirement post-revision snapshot still decodes.
    widened = await load_historical_hub(team=hub_team(members=(WRITER,)), revise_to=hub_team())
    session = await widened.service.get_session(widened.session_id)
    assert session.workflow_blueprint.node_spec(NODE_KEY).config["mas_team"]["members"] == [
        member.model_dump(mode="json") for member in hub_team().members
    ]
    await act(widened, 0, LEAD, assign(REVIEWER))
    assert (await widened.interaction()).decisions[-1].target_agent_id == REVIEWER
    before = await widened.snapshot()
    with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
        await admit(widened, 1, REVIEWER)
    assert await widened.snapshot() == before


@pytest.mark.asyncio
async def test_delegation_label_is_rejected_before_any_admission() -> None:
    # PLAN-001 WP2b (D1-a): DELEGATION left the executed envelope; a workflow
    # declaring it cannot even open a session, so Control never sees a turn.
    with pytest.raises(ValueError, match="mode='delegation' is not executed"):
        await load_historical_hub(team=hub_team(mode="delegation"))


# --- return edge (in_reply_to) ---------------------------------------------------


def message_id(hub: Hub, turn_index: int, sender: str) -> str:
    return durable_message_id(hub.interaction_id, turn_index, sender)


@pytest.mark.asyncio
async def test_worker_message_replies_to_the_assign_that_admitted_it() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    await act(hub, 1, WRITER, "writer evidence")
    await act(hub, 2, LEAD, assign(REVIEWER, context_refs=[message_id(hub, 1, WRITER)]))
    await act(hub, 3, REVIEWER, "reviewer verdict")
    await act(hub, 4, LEAD, conclude("done"))
    messages = (await hub.interaction()).messages
    assert [(m.id, m.sender, m.in_reply_to) for m in messages] == [
        (message_id(hub, 0, LEAD), LEAD, None),
        (message_id(hub, 1, WRITER), WRITER, message_id(hub, 0, LEAD)),
        (message_id(hub, 2, LEAD), LEAD, None),
        (message_id(hub, 3, REVIEWER), REVIEWER, message_id(hub, 2, LEAD)),
        (message_id(hub, 4, LEAD), LEAD, None),
    ]
    # The return edge is derived from the decisions, not stored beside them. The
    # ONLY field WP4a adds to the fact is ``context_refs`` (ruling D4): the
    # relayed message ids, already covered by ``decision_digest``.
    assert set(DurableCoordinationDecision.model_fields) == {
        "id", "interaction_id", "producer_turn_index", "producer_agent_id",
        "producer_outcome_digest", "kind", "target_agent_id", "context_refs",
        "decision_digest", "recorded_at",
    }


@pytest.mark.asyncio
async def test_replayed_worker_commit_reproduces_the_same_return_edge() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    writer = await historical_claim(hub, 1, WRITER)
    first = await commit(hub, writer, "writer evidence")
    before = await hub.snapshot()
    replay = await commit(hub, writer, "writer evidence")
    assert replay == first
    assert await hub.snapshot() == before
    stored = await hub.interaction()
    assert stored.messages[1].in_reply_to == message_id(hub, 0, LEAD)
    # Re-admission of the committed worker turn re-binds the return edge too.
    again = await admit(hub, 1, WRITER)
    assert again.status is TurnStatus.COMPLETED
    assert await hub.snapshot() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("tampered", [None, "msg-elsewhere"])
async def test_tampered_return_edge_is_rejected_before_the_next_effect(
    tampered: str | None,
) -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    await act(hub, 1, WRITER, "writer evidence")
    session = await hub.service.get_session(hub.session_id)
    interaction = session.durable_interactions[hub.interaction_id]
    messages = tuple(
        m.model_copy(update={"in_reply_to": tampered}) if m.sender == WRITER else m
        for m in interaction.messages
    )
    session.durable_interactions[hub.interaction_id] = interaction.model_copy(
        update={"messages": messages}
    )
    await hub.store.put(session)
    before = await hub.snapshot()

    # The next coordinator admission re-binds every committed turn (the
    # consumed assign's target included) before any effect.
    with pytest.raises(RuntimeError, match="committed child message is incomplete"):
        await complete(hub, None)
    assert await hub.snapshot() == before


@pytest.mark.asyncio
async def test_coordinator_and_static_recipe_messages_reply_to_nothing() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, conclude("nothing to delegate"))
    assert [m.in_reply_to for m in (await hub.interaction()).messages] == [None]

    static = await load_historical_hub(team=hub_team(topology="pipeline"))
    await act(static, 0, WRITER, "writer says")
    await act(static, 1, REVIEWER, "reviewer says")
    stored = await static.interaction()
    assert [m.in_reply_to for m in stored.messages] == [None, None]
    assert stored.decisions == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["assign-only", "worker-returned"])
async def test_completion_requires_a_conclude_from_the_last_turn(stage: str) -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    if stage == "worker-returned":
        await act(hub, 1, WRITER, "writer evidence")
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match="before the orchestrator concludes"):
        await complete(hub, "anything")

    assert await hub.snapshot() == before
    assert (await hub.interaction()).status is InteractionStatus.RUNNING


@pytest.mark.asyncio
async def test_completion_rechecks_every_stored_fact() -> None:
    hub = await load_historical_hub()
    await act(hub, 0, LEAD, assign(WRITER))
    await act(hub, 1, WRITER, "writer evidence")
    await act(hub, 2, LEAD, conclude("ok"))
    session = await hub.service.get_session(hub.session_id)
    interaction = session.durable_interactions[hub.interaction_id]
    first, last = interaction.decisions
    session.durable_interactions[hub.interaction_id] = interaction.model_copy(
        update={"decisions": (first.model_copy(update={"decision_digest": "f" * 64}), last)}
    )
    await hub.store.put(session)
    before = await hub.snapshot()

    with pytest.raises(RuntimeError, match="coordination fact conflict"):
        await complete(hub, "ok")

    assert await hub.snapshot() == before


@pytest.mark.asyncio
async def test_static_recipe_keeps_all_members_rule_and_carries_no_decision() -> None:
    hub = await load_historical_hub(team=hub_team(topology="pipeline"))
    # No decision is required and no decision is accepted.
    writer = await admit(hub, 0, WRITER)
    before = await hub.snapshot()
    with pytest.raises(RuntimeError, match="only the orchestrator turn of an autonomous"):
        await commit(hub, writer, assign(REVIEWER))
    assert await hub.snapshot() == before
    await commit(hub, writer, assign(REVIEWER), decision=None)
    assert (await hub.interaction()).decisions == ()
    # Completion still needs every declared member.
    with pytest.raises(RuntimeError, match="every declared member turn"):
        await complete(hub, None)
    await act(hub, 1, REVIEWER, "reviewer says")
    completed = await complete(hub, None)
    assert completed.status is InteractionStatus.COMPLETED
    assert completed.decisions == ()


@pytest.mark.asyncio
async def test_decisions_round_trip_sqlite_and_replay_exactly(tmp_path: Path) -> None:
    path = tmp_path / "decisions.sqlite"
    hub = await load_historical_hub(SqliteSessionStore(path))
    await act(hub, 0, LEAD, assign(WRITER, expected_output="draft"))
    await act(hub, 1, WRITER, "writer evidence")
    await act(hub, 2, LEAD, conclude("accepted"))
    completed = await complete(hub, "accepted")
    before = await hub.snapshot()

    reopened = SessionService(SqliteSessionStore(path))
    stored = await reopened.get_durable_interaction(hub.session_id, hub.interaction_id)
    assert stored is not None
    assert stored.decisions == completed.decisions
    assert [fact.model_dump(mode="json") for fact in stored.decisions] == [
        fact.model_dump(mode="json") for fact in completed.decisions
    ]
    assert (await reopened.get_session(hub.session_id)).model_dump(mode="json") == before

    gate_fn = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()
    replay = await ControlPlane(reopened, gate_fn=gate_fn).commit_interaction_result(
        hub.session_id,
        interaction_id=hub.interaction_id,
        execution_id=hub.parent_id,
        coordinator=CoordinatorOutcome(summary="accepted"),
    )
    assert replay == completed
    assert (await reopened.get_session(hub.session_id)).model_dump(mode="json") == before
