"""Control-owned durable interaction state bookkeeping.

Pure helpers that mutate a ``RuntimeSession`` in place, mirroring
``session_interactions.py``. They are invoked ONLY by ``SessionService`` (the
single writer). Each mutation bumps the ``DurableInteraction.version`` append
counter and is idempotent-friendly: re-recording the same logical turn /
message / outcome does not double-append.

The durable aggregate is the authoritative source of truth (full message
content); the ``InteractionLogRecord`` projection is unaffected.

PLAN-20260809-001 WP2a/WP2b/WP4a/WP4b — autonomous orchestration (ADR-0013):
the session orchestrator's own turn (actor ``ORCHESTRATOR_ACTOR_ID``, never a
roster member) produces the ``DurableCoordinationDecision`` in the SAME atomic
write as that turn; a sub-agent turn's ``in_reply_to`` is the orchestrator
message whose ``assign`` admitted it; completion is the recorded ``conclude``.
Control derives none of this itself: every enablement / reply / completion /
admissibility question is ONE call into ``hydramind.mas.protocol_semantics``
over :func:`protocol_facts`, compared with the caller's proposal. The recipe
and its orchestration mode come from the admitted ``mas_team``
(``admitted_team_spec``), never from a caller's label or a field's presence
(G-01); the interaction kind is likewise the admitted node's and a caller's
label is only cross-checked (WP4d, G-02). Every recipe — declared BROADCAST /
PIPELINE included — is gated at admission by ``enabled_slots`` (WP4d, G-03).
Control keeps identity, the lease, idempotent replay, the atomic write,
digest binding and the fact integrity re-check (``_assert_coordination_facts``,
R-08). A turn index is a store sequence number and appears in error text only.
"""

from __future__ import annotations

import json
from datetime import datetime

import hydramind.control.interaction_turn_lease as turn_lease_bookkeeping
import hydramind.control.session_execution as execution_bookkeeping
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    FailureCategory,
    ProposedTransitionKind,
)
from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.gate_contracts import (
    GateDisposition,
    GateResult,
)
from hydramind.control.gate_routes import GateRoute, gate_route
from hydramind.control.interaction_result_binding import (
    admitted_interaction_kind,
    admitted_team_spec,
    assert_interaction_matches_team,
    team_member_ids,
    validate_interaction_result_binding,
)
from hydramind.control.interaction_state import (
    CoordinationAssignment,
    CoordinationDecision,
    DurableCoordinationDecision,
    DurableInteraction,
    DurableInteractionKind,
    DurableMessage,
    DurableProtocolOutcome,
    DurableTurn,
    InteractionStatus,
    MessageRole,
    TurnStatus,
    coordination_decision_digest,
    coordination_decision_id,
    durable_interaction_id,
    durable_message_id,
    parse_coordination_decision,
    protocol_facts,
)
from hydramind.control.models import RuntimeSession
from hydramind.control.states import AttemptStatus
from hydramind.mas.contracts import ORCHESTRATOR_ACTOR_ID, TeamSpec
from hydramind.mas.protocol_outcomes import CoordinatorOutcome
from hydramind.mas.protocol_semantics import (
    admissible_decision,
    enabled_slots,
    is_complete,
    reply_target,
)


class DurableInteractionConflictError(RuntimeError):
    """Raised when one durable identity is replayed with different bindings."""


def _bumped(
    interaction: DurableInteraction,
    *,
    now: datetime,
    **updates: object,
) -> DurableInteraction:
    return interaction.model_copy(
        update={
            **updates,
            "version": interaction.version + 1,
            "updated_at": now,
        }
    )


def _execution_assignment(session: RuntimeSession, node_key: str, execution_id: str) -> str:
    parent, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
    if parent.node_key != node_key or node.key != node_key:
        raise DurableInteractionConflictError("child assignment belongs to a different node")
    if parent.assignment_id is None:
        raise DurableInteractionConflictError("parent execution assignment binding is missing")
    return parent.assignment_id


def start_durable_interaction(
    session: RuntimeSession,
    *,
    interaction_id: str,
    node_key: str,
    execution_id: str,
    interaction_kind: DurableInteractionKind = "team",
    team_id: str | None,
    protocol_mode: str | None,
    topology: str | None,
    member_ids: tuple[str, ...],
    workspace_id: str | None,
    now: datetime,
) -> DurableInteraction:
    """Create (or return existing) the durable interaction aggregate.

    Idempotent: if the interaction already exists it is returned unchanged so a
    duplicate/replayed start does not reset version or recorded turns.
    """

    assignment_id = _execution_assignment(session, node_key, execution_id)
    if interaction_id != durable_interaction_id(session.id, node_key, assignment_id):
        raise DurableInteractionConflictError("durable interaction assignment address conflicts")
    existing = session.durable_interactions.get(interaction_id)
    if existing is not None:
        _assert_interaction_binding(
            existing,
            assignment_id=assignment_id,
            session_id=session.id,
            node_key=node_key,
            execution_id=execution_id,
            interaction_kind=interaction_kind,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
            include_execution_id=True,
            conflict_prefix="durable interaction conflict",
        )
        return existing
    require_node_execution_authority(session, node_key)
    # G-01 (WP4a): the caller's labels must restate the admitted team at the
    # FIRST admission; a label never selects the rule set (that is read from
    # ``admitted_team_spec`` on every admission and commit). G-02 (WP4d): the
    # interaction kind is derived from the admitted node the same way; a
    # disagreeing label is rejected here, before the aggregate exists.
    team = _admitted_team_for(session, node_key=node_key)
    derived_kind = admitted_interaction_kind(team)
    if interaction_kind != derived_kind:
        raise DurableInteractionConflictError(
            f"child execution admission conflict: interaction kind label "
            f"{interaction_kind!r} conflicts with the admitted node, which fixes "
            f"{derived_kind!r}"
        )
    if team is not None:
        try:
            assert_interaction_matches_team(
                team,
                team_id=team_id,
                protocol_mode=protocol_mode,
                topology=topology,
                member_ids=member_ids,
                workspace_id=workspace_id,
            )
        except ValueError as exc:
            raise DurableInteractionConflictError(
                f"child execution admission conflict: {exc}"
            ) from exc
    interaction = DurableInteraction(
        id=interaction_id,
        session_id=session.id,
        node_key=node_key,
        execution_id=execution_id,
        assignment_id=assignment_id,
        interaction_kind=interaction_kind,
        team_id=team_id,
        protocol_mode=protocol_mode,
        topology=topology,
        member_ids=member_ids,
        workspace_id=workspace_id,
        status=InteractionStatus.RUNNING,
        version=1,
        created_at=now,
        updated_at=now,
    )
    session.durable_interactions[interaction_id] = interaction
    session.updated_at = now
    return interaction


def _assert_interaction_binding(
    interaction: DurableInteraction,
    *,
    assignment_id: str,
    session_id: str,
    node_key: str,
    execution_id: str,
    interaction_kind: DurableInteractionKind,
    team_id: str | None,
    protocol_mode: str | None,
    topology: str | None,
    member_ids: tuple[str, ...],
    workspace_id: str | None,
    include_execution_id: bool,
    conflict_prefix: str,
) -> None:
    expected: dict[str, object] = {
        "id": durable_interaction_id(session_id, node_key, assignment_id),
        "assignment_id": assignment_id,
        "session_id": session_id,
        "node_key": node_key,
        "interaction_kind": interaction_kind,
        "team_id": team_id,
        "protocol_mode": protocol_mode,
        "topology": topology,
        "member_ids": member_ids,
        "workspace_id": workspace_id,
    }
    if include_execution_id:
        expected["execution_id"] = execution_id
    for field_name, expected_value in expected.items():
        actual_value = getattr(interaction, field_name)
        if actual_value != expected_value:
            raise DurableInteractionConflictError(
                f"{conflict_prefix}: {field_name} is {actual_value!r}, not {expected_value!r}"
            )


def _assert_turn_binding(
    turn: DurableTurn,
    *,
    actor_id: str,
    attempt_id: str,
    execution_id: str,
    harness_id: str,
    trace_id: str,
    request_digest: str,
) -> None:
    expected = {
        "agent_id": actor_id,
        "attempt_id": attempt_id,
        "parent_execution_id": execution_id,
        "harness_id": harness_id,
        "trace_id": trace_id,
        "request_digest": request_digest,
    }
    for field_name, expected_value in expected.items():
        actual_value = getattr(turn, field_name)
        if actual_value != expected_value:
            raise DurableInteractionConflictError(
                f"child execution admission conflict: {field_name} is "
                f"{actual_value!r}, not {expected_value!r}"
            )


def _assert_recovered_turn_payload(
    turn: DurableTurn,
    *,
    actor_id: str,
    harness_id: str,
    request_digest: str,
) -> None:
    """Keep logical child input immutable while rebinding a recovered claim."""

    expected = {
        "agent_id": actor_id,
        "harness_id": harness_id,
        "request_digest": request_digest,
    }
    for field_name, expected_value in expected.items():
        actual_value = getattr(turn, field_name)
        if actual_value != expected_value:
            raise DurableInteractionConflictError(
                f"child execution admission conflict: {field_name} is "
                f"{actual_value!r}, not {expected_value!r}"
            )


def _assert_committed_turn_reusable(
    session: RuntimeSession,
    interaction: DurableInteraction,
    turn: DurableTurn,
    *,
    actor_id: str,
    execution_id: str,
    harness_id: str,
    trace_id: str,
    request_digest: str,
) -> None:
    """Validate a complete child authority before returning it without replay."""

    _assert_recovered_turn_payload(
        turn,
        actor_id=actor_id,
        harness_id=harness_id,
        request_digest=request_digest,
    )
    outcome = turn.admitted_outcome
    gate_result = turn.committed_gate_result
    if (
        turn.status is not TurnStatus.COMPLETED
        or turn.completed_at is None
        or turn.attempt_id is None
        or turn.parent_execution_id is None
        or turn.trace_id is None
        or turn.admitted_outcome_digest is None
        or outcome is None
        or gate_result is None
        or len(outcome.proposed_transitions) != 1
    ):
        raise DurableInteractionConflictError(
            "child execution admission conflict: committed child authority is incomplete"
        )
    if (
        turn.interaction_id != interaction.id
        or turn.id != f"turn-{interaction.id}-{turn.turn_index}"
        or turn.attempt_id
        != f"attempt-{interaction.id}-{turn.turn_index}-{turn.parent_execution_id}"
        or outcome.canonical_digest() != turn.admitted_outcome_digest
        or outcome.session_id != session.id
        or outcome.node_key != interaction.node_key
        or outcome.execution_id != turn.attempt_id
        or outcome.harness_id != turn.harness_id
        or outcome.trace_id != turn.trace_id
        or outcome.report.execution_id != turn.attempt_id
        or outcome.report.harness_id != turn.harness_id
        or outcome.report.trace_id != turn.trace_id
        or outcome.report.node_key != interaction.node_key
        or outcome.report.lease_token != outcome.lease_token
    ):
        raise DurableInteractionConflictError(
            "child execution admission conflict: committed child outcome is inconsistent"
        )
    proposal = outcome.proposed_transitions[0]
    try:
        GateResult.model_validate_json(gate_result.model_dump_json(), strict=True)
    except ValueError as exc:
        raise DurableInteractionConflictError("committed child GateResult is invalid") from exc
    subject = gate_result.subject
    if (
        gate_result.disposition is not GateDisposition.AUTHORIZE_PROPOSAL
        or outcome.failure is not FailureCategory.NONE
        or proposal.kind is not ProposedTransitionKind.COMPLETE
        or subject.kind != "episode"
        or subject.session_id != session.id
        or subject.node_key != interaction.node_key
        or subject.execution_id != turn.attempt_id
        or subject.trace_id != turn.trace_id
        or subject.outcome_digest != turn.admitted_outcome_digest
        or subject.proposal != proposal
        or gate_result.gate_policy != turn.gate_policy
    ):
        raise DurableInteractionConflictError(
            "child execution admission conflict: committed child GateResult "
            "does not authorize the stored outcome"
        )
    message = interaction.message_by_id(
        durable_message_id(interaction.id, turn.turn_index, turn.agent_id)
    )
    if (
        message is None
        or message.interaction_id != interaction.id
        or message.turn_index != turn.turn_index
        or message.sender != turn.agent_id
        or message.role is not MessageRole.AGENT
        or message.content != child_result_content(outcome)
        or message.in_reply_to != _derived_reply_target(session, interaction, turn)
    ):
        raise DurableInteractionConflictError(
            "child execution admission conflict: committed child message is incomplete"
        )
    try:
        old_parent, old_node = execution_bookkeeping.find_attempt_by_id(
            session,
            turn.parent_execution_id,
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise DurableInteractionConflictError(
            "child execution admission conflict: prior parent execution is missing"
        ) from exc
    current_assignment = _execution_assignment(session, interaction.node_key, execution_id)
    if (
        interaction.assignment_id is None
        or old_parent.assignment_id is None
        or old_parent.assignment_id != interaction.assignment_id
        or old_parent.assignment_id != current_assignment
    ):
        raise DurableInteractionConflictError("committed child assignment binding conflicts")
    if old_node.key != interaction.node_key or (
        turn.parent_execution_id != execution_id and old_parent.status is not AttemptStatus.ABORTED
    ):
        raise DurableInteractionConflictError(
            "child execution admission conflict: prior parent execution is inconsistent"
        )
    if turn.parent_execution_id == execution_id:
        _assert_turn_binding(
            turn,
            actor_id=actor_id,
            attempt_id=turn.attempt_id,
            execution_id=execution_id,
            harness_id=harness_id,
            trace_id=trace_id,
            request_digest=request_digest,
        )


def _admitted_team_for(
    session: RuntimeSession,
    *,
    node_key: str,
) -> TeamSpec | None:
    try:
        return admitted_team_spec(session, node_key=node_key)
    except (ValueError, KeyError) as exc:
        raise DurableInteractionConflictError(
            f"child execution admission conflict: {exc}"
        ) from exc


def _admitted_team(session: RuntimeSession, interaction: DurableInteraction) -> TeamSpec | None:
    return _admitted_team_for(session, node_key=interaction.node_key)


def _autonomous(team: TeamSpec | None) -> bool:
    return team is not None and team.protocol.orchestration == "autonomous"


def _derived_reply_target(
    session: RuntimeSession,
    interaction: DurableInteraction,
    turn: DurableTurn,
) -> str | None:
    """The return edge mas derives from the recorded decisions; the stored copy must agree."""

    team = _admitted_team(session, interaction)
    if team is None:
        return None
    return reply_target(team.protocol, protocol_facts(interaction), turn.turn_index, turn.agent_id)


def _assert_coordination_facts(
    session: RuntimeSession,
    interaction: DurableInteraction,
    team: TeamSpec,
) -> None:
    """Re-bind every stored decision to its committed producer before any effect.

    A fact that names a foreign interaction, a producer other than the
    orchestrator, a producer outcome digest that no longer matches, or content
    whose re-parse does not reproduce the recorded kind/target/refs/digest is a
    corrupt coordination fact (PLAN-20260809-001 WP0R R-08) and fails closed
    here. Every committed answer to an ``assign`` (the return the next admission
    depends on, WP2b) must still bind as well.
    """

    previous_index = -1
    for decision in interaction.decisions:
        producer = interaction.turn_by_index(decision.producer_turn_index)
        if (
            decision.interaction_id != interaction.id
            or decision.id
            != coordination_decision_id(interaction.id, decision.producer_turn_index)
            or decision.producer_turn_index <= previous_index
            or decision.producer_agent_id != ORCHESTRATOR_ACTOR_ID
            or producer is None
            or producer.agent_id != ORCHESTRATOR_ACTOR_ID
            or producer.status is not TurnStatus.COMPLETED
            or producer.admitted_outcome_digest != decision.producer_outcome_digest
            or producer.parent_execution_id is None
            or producer.harness_id is None
            or producer.trace_id is None
            or producer.request_digest is None
        ):
            raise DurableInteractionConflictError(
                "coordination fact conflict: decision is not bound to a committed "
                "orchestrator turn of this interaction"
            )
        previous_index = decision.producer_turn_index
        _assert_committed_turn_reusable(
            session,
            interaction,
            producer,
            actor_id=producer.agent_id,
            execution_id=producer.parent_execution_id,
            harness_id=producer.harness_id,
            trace_id=producer.trace_id,
            request_digest=producer.request_digest,
        )
        message = interaction.message_by_id(
            durable_message_id(interaction.id, producer.turn_index, producer.agent_id)
        )
        parsed = None if message is None else parse_coordination_decision(message.content)
        assignment = parsed if isinstance(parsed, CoordinationAssignment) else None
        if (
            parsed is None
            or parsed.kind != decision.kind
            or coordination_decision_digest(parsed) != decision.decision_digest
            or decision.target_agent_id != (None if assignment is None else assignment.target)
            or decision.context_refs != (() if assignment is None else assignment.context_refs)
        ):
            raise DurableInteractionConflictError(
                "coordination fact conflict: decision diverges from its producer's "
                "committed content"
            )
    facts = protocol_facts(interaction)
    for answer in interaction.turns:
        if (
            answer.status is not TurnStatus.COMPLETED
            or reply_target(team.protocol, facts, answer.turn_index, answer.agent_id) is None
        ):
            continue
        if (
            answer.parent_execution_id is None
            or answer.harness_id is None
            or answer.trace_id is None
            or answer.request_digest is None
        ):
            raise DurableInteractionConflictError(
                "coordination fact conflict: the consumed assignment has no bound return"
            )
        _assert_committed_turn_reusable(
            session,
            interaction,
            answer,
            actor_id=answer.agent_id,
            execution_id=answer.parent_execution_id,
            harness_id=answer.harness_id,
            trace_id=answer.trace_id,
            request_digest=answer.request_digest,
        )


def _assert_enabled(
    interaction: DurableInteraction,
    team: TeamSpec,
    *,
    turn_index: int,
    actor_id: str,
    reclaim: bool,
) -> None:
    """The protocol's enabled set is the ONLY thing that admits an actor.

    Control adds one storage rule: a new turn is appended right after the last
    committed one (``reclaim`` re-claims an existing PENDING store position).
    The wording below reads the recorded facts for the error text only.
    """

    try:
        enabled = enabled_slots(team.protocol, team_member_ids(team), protocol_facts(interaction))
    except ValueError as exc:
        raise DurableInteractionConflictError(f"coordination fact conflict: {exc}") from exc
    committed = [turn.turn_index for turn in interaction.turns if turn.status is TurnStatus.COMPLETED]
    expected_index = turn_index if reclaim else 1 + max(committed, default=-1)
    if actor_id in enabled and turn_index == expected_index:
        return
    prefix = "child execution admission conflict: "
    if not _autonomous(team):
        enabled_text = ", ".join(sorted(enabled)) or "nobody"
        raise DurableInteractionConflictError(
            f"{prefix}the declared {team.protocol.topology.value} recipe enables "
            f"{enabled_text} at turn {expected_index}, not {actor_id!r} at turn {turn_index}"
        )
    if not interaction.decisions:
        raise DurableInteractionConflictError(
            f"{prefix}no coordination decision admits {actor_id!r}; only the orchestrator "
            f"{ORCHESTRATOR_ACTOR_ID!r} may act"
        )
    latest = max(interaction.decisions, key=lambda item: item.producer_turn_index)
    if not enabled:
        raise DurableInteractionConflictError(
            f"{prefix}the orchestrator concluded at turn {latest.producer_turn_index}; "
            "no further actor is admissible"
        )
    if ORCHESTRATOR_ACTOR_ID in enabled:
        raise DurableInteractionConflictError(
            f"{prefix}the assignment to {latest.target_agent_id!r} is consumed; only the "
            f"orchestrator {ORCHESTRATOR_ACTOR_ID!r} may act at turn {expected_index}, not "
            f"{actor_id!r} at turn {turn_index}"
        )
    raise DurableInteractionConflictError(
        f"{prefix}the latest assignment admits only {latest.target_agent_id!r} at turn "
        f"{expected_index}, not {actor_id!r} at turn {turn_index}"
    )


def _coordination_fact(
    interaction: DurableInteraction,
    team: TeamSpec,
    turn: DurableTurn,
    *,
    decision: CoordinationDecision | None,
    content: str,
    outcome_digest: str,
    now: datetime,
) -> DurableCoordinationDecision:
    """Build the orchestrator turn's fact from the SAME content Control commits.

    Control re-parses the committed content itself and refuses anything that
    does not reproduce the decision Orchestration handed over (binding); the
    protocol admissibility of the decision is mas's verdict. There is no
    default: an orchestrator turn without an admissible decision is not committed.
    """

    recomputed = parse_coordination_decision(content)
    if decision is None or recomputed is None:
        raise DurableInteractionConflictError(
            "coordination decision conflict: the orchestrator turn produced no "
            "admissible assign/conclude decision"
        )
    if recomputed != decision:
        raise DurableInteractionConflictError(
            "coordination decision conflict: the supplied decision does not match "
            "the committed orchestrator content"
        )
    if any(item.producer_turn_index == turn.turn_index for item in interaction.decisions):
        raise DurableInteractionConflictError(
            "coordination decision conflict: the producer turn already recorded a decision"
        )
    violations = admissible_decision(
        team.protocol, team_member_ids(team), protocol_facts(interaction), turn.agent_id, decision
    )
    if violations:
        raise DurableInteractionConflictError(f"coordination decision conflict: {violations[0]}")
    assignment = decision if isinstance(decision, CoordinationAssignment) else None
    return DurableCoordinationDecision(
        id=coordination_decision_id(interaction.id, turn.turn_index),
        interaction_id=interaction.id,
        producer_turn_index=turn.turn_index,
        producer_agent_id=turn.agent_id,
        producer_outcome_digest=outcome_digest,
        kind=decision.kind,
        target_agent_id=None if assignment is None else assignment.target,
        context_refs=() if assignment is None else assignment.context_refs,
        decision_digest=coordination_decision_digest(decision),
        recorded_at=now,
    )


def admit_durable_child_execution(
    session: RuntimeSession,
    *,
    interaction_id: str,
    node_key: str,
    execution_id: str,
    interaction_kind: DurableInteractionKind,
    turn_index: int,
    actor_id: str,
    request_digest: str,
    harness_id: str,
    trace_id: str,
    lease_owner: str,
    lease_token: str | None,
    lease_ttl_seconds: int,
    team_id: str | None,
    protocol_mode: str | None,
    topology: str | None,
    member_ids: tuple[str, ...],
    workspace_id: str | None,
    now: datetime,
) -> tuple[DurableInteraction, bool]:
    """Atomically prepare one child occurrence and its pre-effect lease."""

    assignment_id = _execution_assignment(session, node_key, execution_id)
    if interaction_id != durable_interaction_id(session.id, node_key, assignment_id):
        raise DurableInteractionConflictError("child execution assignment address conflicts")
    interaction = session.durable_interactions.get(interaction_id)
    existing_turn = interaction.turn_by_index(turn_index) if interaction is not None else None
    if existing_turn is None or existing_turn.status is not TurnStatus.COMPLETED:
        require_node_execution_authority(session, node_key)
    if interaction is None:
        interaction = start_durable_interaction(
            session,
            interaction_id=interaction_id,
            node_key=node_key,
            execution_id=execution_id,
            interaction_kind=interaction_kind,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
            now=now,
        )
    else:
        _assert_interaction_binding(
            interaction,
            assignment_id=assignment_id,
            session_id=session.id,
            node_key=node_key,
            execution_id=execution_id,
            interaction_kind=interaction_kind,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
            include_execution_id=False,
            conflict_prefix="child execution admission conflict",
        )

    attempt_id = f"attempt-{interaction_id}-{turn_index}-{execution_id}"
    existing_turn = interaction.turn_by_index(turn_index)
    team = _admitted_team(session, interaction)
    if team is not None and (
        existing_turn is None or existing_turn.status is not TurnStatus.COMPLETED
    ):
        # Before ANY effect: under autonomous orchestration the stored
        # coordination facts must still bind to their producers (R-08); under
        # EVERY recipe — declared BROADCAST / PIPELINE included (WP4d, G-03) —
        # only an actor the protocol enables may claim the next store position.
        if _autonomous(team):
            _assert_coordination_facts(session, interaction, team)
        _assert_enabled(
            interaction,
            team,
            turn_index=turn_index,
            actor_id=actor_id,
            reclaim=existing_turn is not None,
        )
    if existing_turn is not None:
        if existing_turn.status is TurnStatus.COMPLETED:
            _assert_committed_turn_reusable(
                session,
                interaction,
                existing_turn,
                actor_id=actor_id,
                execution_id=execution_id,
                harness_id=harness_id,
                trace_id=trace_id,
                request_digest=request_digest,
            )
            return interaction, False
        binding_execution_id = execution_id
        binding_attempt_id = attempt_id
        if existing_turn.parent_execution_id != execution_id:
            resumable_claim = (
                interaction.recovered_from_turn_index == turn_index
                and existing_turn.status is TurnStatus.PENDING
                and not turn_lease_bookkeeping.has_turn_lease_metadata(existing_turn)
                and existing_turn.admitted_outcome_digest is None
                and existing_turn.admitted_outcome is None
                and existing_turn.committed_gate_result is None
                and existing_turn.completed_at is None
            )
            if not resumable_claim:
                raise DurableInteractionConflictError(
                    "child execution admission conflict: parent_execution_id is "
                    f"{existing_turn.parent_execution_id!r}, not {execution_id!r}"
                )
            _assert_recovered_turn_payload(
                existing_turn,
                actor_id=actor_id,
                harness_id=harness_id,
                request_digest=request_digest,
            )
            existing_turn = existing_turn.model_copy(
                update={
                    "attempt_id": attempt_id,
                    "parent_execution_id": execution_id,
                    "trace_id": trace_id,
                }
            )
            interaction = _bumped(
                interaction,
                now=now,
                turns=tuple(
                    existing_turn if turn.turn_index == turn_index else turn
                    for turn in interaction.turns
                ),
            )
            session.durable_interactions[interaction_id] = interaction
            session.updated_at = now
            binding_execution_id = execution_id
            binding_attempt_id = attempt_id
        _assert_turn_binding(
            existing_turn,
            actor_id=actor_id,
            attempt_id=binding_attempt_id,
            execution_id=binding_execution_id,
            harness_id=harness_id,
            trace_id=trace_id,
            request_digest=request_digest,
        )
        if turn_lease_bookkeeping.is_turn_lease_live(existing_turn, as_of=now):
            if existing_turn.turn_lease_owner != lease_owner:
                raise DurableInteractionConflictError(
                    "child execution admission conflict: live lease owner is "
                    f"{existing_turn.turn_lease_owner!r}, not {lease_owner!r}"
                )
            if lease_token is not None and existing_turn.turn_lease_token != lease_token:
                raise DurableInteractionConflictError(
                    "child execution admission conflict: live lease token differs"
                )
            return interaction, False

    admitted = turn_lease_bookkeeping.grant_durable_turn_lease(
        session,
        interaction_id=interaction_id,
        turn_index=turn_index,
        agent_id=actor_id,
        owner=lease_owner,
        ttl_seconds=lease_ttl_seconds,
        lease_token=lease_token,
        attempt_id=attempt_id,
        parent_execution_id=execution_id,
        harness_id=harness_id,
        trace_id=trace_id,
        request_digest=request_digest,
        now=now,
    )
    return admitted, True


def commit_durable_child_execution(
    session: RuntimeSession,
    *,
    interaction_id: str,
    turn_index: int,
    outcome: ExecutionEpisodeOutcome,
    outcome_digest: str,
    gate_result: GateResult,
    now: datetime,
    decision: CoordinationDecision | None = None,
) -> tuple[DurableInteraction, bool]:
    """Atomically retain child outcome/GateResult and its authoritative result.

    ``decision`` is the typed projection Orchestration parsed from the SAME
    content being committed. It is accepted only on the orchestrator turn of an
    autonomous interaction, re-parsed and validated here, and appended to
    ``decisions`` in this single write; any rejection leaves zero writes.
    """

    interaction = _require(session, interaction_id)
    turn = interaction.turn_by_index(turn_index)
    if turn is None:
        raise DurableInteractionConflictError(
            f"child turn {interaction_id!r}:{turn_index} is missing"
        )
    team = _admitted_team(session, interaction)
    orchestrator_turn = _autonomous(team) and turn.agent_id == ORCHESTRATOR_ACTOR_ID
    if decision is not None and not orchestrator_turn:
        raise DurableInteractionConflictError(
            "coordination decision conflict: only the orchestrator turn of an autonomous "
            "interaction may carry a decision"
        )
    if turn.admitted_outcome_digest is not None:
        expected_message = child_result_content(outcome)
        message = interaction.message_by_id(
            durable_message_id(interaction_id, turn_index, turn.agent_id)
        )
        recorded = next(
            (item for item in interaction.decisions if item.producer_turn_index == turn_index),
            None,
        )
        exact = (
            turn.admitted_outcome_digest == outcome_digest
            and turn.admitted_outcome == outcome
            and turn.committed_gate_result == gate_result
            and (
                turn.status is not TurnStatus.COMPLETED
                or (message is not None and message.content == expected_message)
            )
            and (
                decision is None
                or (
                    recorded is not None
                    and recorded.decision_digest == coordination_decision_digest(decision)
                )
            )
        )
        if not exact:
            raise DurableInteractionConflictError(
                f"child execution {turn.attempt_id!r} already has a different commit"
            )
        return interaction, False

    proposal = outcome.proposed_transitions[0]
    authorizing = gate_result.disposition is GateDisposition.AUTHORIZE_PROPOSAL
    completed = (
        authorizing
        and outcome.failure is FailureCategory.NONE
        and proposal.kind is ProposedTransitionKind.COMPLETE
    )
    failed = gate_route(
        gate_result, session.orchestration
    ) is GateRoute.LEGALITY_FAILED or (
        authorizing
        and (
            outcome.failure is not FailureCategory.NONE
            or proposal.kind is not ProposedTransitionKind.COMPLETE
        )
    )
    committed_turn = turn_lease_bookkeeping.clear_turn_lease(turn).model_copy(
        update={
            "status": (
                TurnStatus.COMPLETED
                if completed
                else TurnStatus.FAILED
                if failed
                else TurnStatus.PENDING
            ),
            "completed_at": now if completed else None,
            "admitted_outcome_digest": outcome_digest,
            "admitted_outcome": ExecutionEpisodeOutcome.model_validate_json(
                outcome.canonical_json()
            ),
            "committed_gate_result": gate_result,
        }
    )
    turns = tuple(
        committed_turn if item.turn_index == turn_index else item for item in interaction.turns
    )
    messages = interaction.messages
    if completed:
        content = child_result_content(outcome)
        message = DurableMessage(
            id=durable_message_id(interaction_id, turn_index, turn.agent_id),
            interaction_id=interaction_id,
            turn_index=turn_index,
            sender=turn.agent_id,
            role=MessageRole.AGENT,
            content=content,
            # Return edge (WP2b): mas derives which orchestrator message this
            # turn answers; declared recipes and the orchestrator answer nothing.
            in_reply_to=_derived_reply_target(session, interaction, turn),
            created_at=now,
        )
        messages = (*messages, message)
    decisions = interaction.decisions
    if completed and orchestrator_turn and team is not None:
        # Single writer, single write: the fact lands with the turn or not at all.
        decisions = (
            *decisions,
            _coordination_fact(
                interaction,
                team,
                turn,
                decision=decision,
                content=content,
                outcome_digest=outcome_digest,
                now=now,
            ),
        )
    updated = _bumped(
        interaction,
        now=now,
        turns=turns,
        messages=messages,
        decisions=decisions,
    )
    session.durable_interactions[interaction_id] = updated
    session.updated_at = now
    return updated, True


def child_result_content(outcome: ExecutionEpisodeOutcome) -> str:
    """The authoritative message content Control commits for one child outcome.

    This is the ONLY input of the typed coordination projection on both sides
    (Orchestration parses it before the commit, Control re-parses it inside).
    """

    if outcome.final_result is not None:
        return outcome.final_result
    text = outcome.report.output.get("text")
    if isinstance(text, str):
        return text
    return json.dumps(
        outcome.report.output,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _require(session: RuntimeSession, interaction_id: str) -> DurableInteraction:
    interaction = session.durable_interactions.get(interaction_id)
    if interaction is None:
        raise KeyError(
            f"durable interaction {interaction_id!r} not started for session {session.id!r}"
        )
    if (
        interaction.assignment_id is None or interaction.id != interaction_id
        or interaction.session_id != session.id or interaction.node_key not in session.nodes
        or interaction.id != durable_interaction_id(
            session.id, interaction.node_key, interaction.assignment_id,
        )
    ):
        raise DurableInteractionConflictError("stored interaction assignment scope conflicts")
    return interaction


def _validated_protocol_outcome(
    *,
    coordinator: CoordinatorOutcome | None,
    now: datetime,
) -> DurableProtocolOutcome | None:
    if coordinator is None:
        return None
    try:
        return DurableProtocolOutcome.model_validate_json(
            json.dumps(
                {
                    "coordinator": coordinator.model_dump(mode="python"),
                    "recorded_at": now.isoformat(),
                }
            ),
            strict=True,
        )
    except (TypeError, ValueError) as exc:
        raise DurableInteractionConflictError(
            "durable interaction result payload is invalid"
        ) from exc


def commit_durable_interaction_result(
    session: RuntimeSession,
    *,
    interaction_id: str,
    coordinator: CoordinatorOutcome | None = None,
    now: datetime,
) -> DurableInteraction:
    """Atomically complete a team only from fully gated child facts."""

    interaction = _require(session, interaction_id)
    if (
        interaction.session_id != session.id
        or interaction.id != interaction_id
        or interaction.assignment_id is None
        or interaction.id != durable_interaction_id(
            session.id, interaction.node_key, interaction.assignment_id,
        )
    ):
        raise DurableInteractionConflictError("durable interaction result identity conflicts")
    requested_outcome = _validated_protocol_outcome(coordinator=coordinator, now=now)
    if interaction.status not in {InteractionStatus.RUNNING, InteractionStatus.COMPLETED}:
        raise DurableInteractionConflictError(
            f"durable interaction cannot complete while {interaction.status.value}"
        )
    ordered_turns = tuple(sorted(interaction.turns, key=lambda item: item.turn_index))
    try:
        _, original_parent_node = execution_bookkeeping.find_attempt_by_id(
            session, interaction.execution_id
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise DurableInteractionConflictError(
            "durable interaction original parent is missing"
        ) from exc
    if original_parent_node.key != interaction.node_key:
        raise DurableInteractionConflictError("durable interaction original parent conflicts")
    contiguous = (
        bool(interaction.member_ids)
        and bool(ordered_turns)
        and tuple(turn.turn_index for turn in ordered_turns) == tuple(range(len(ordered_turns)))
        and len(interaction.messages) == len(ordered_turns)
    )
    team = _admitted_team(session, interaction)
    autonomous = _autonomous(team)
    # The roster may record its members; autonomous orchestration also records the hub.
    actors = (*interaction.member_ids, *((ORCHESTRATOR_ACTOR_ID,) if autonomous else ()))
    if not contiguous or any(turn.agent_id not in actors for turn in ordered_turns):
        raise DurableInteractionConflictError(
            "durable interaction cannot complete from inconsistent child turns"
            if autonomous
            else "durable interaction cannot complete before every declared member turn"
        )
    if team is not None:
        if autonomous:
            _assert_coordination_facts(session, interaction, team)
        # Completion is the protocol's verdict over the recorded facts (WP4a):
        # the recorded conclude under autonomous orchestration, every roster
        # member acted under a declared recipe — never a count Control derives.
        if not is_complete(team.protocol, team_member_ids(team), protocol_facts(interaction)):
            raise DurableInteractionConflictError(
                "durable interaction cannot complete before the orchestrator concludes"
                if autonomous
                else "durable interaction cannot complete before every declared member turn"
            )
    for turn in ordered_turns:
        if (
            turn.parent_execution_id is None
            or turn.harness_id is None
            or turn.trace_id is None
            or turn.request_digest is None
        ):
            raise DurableInteractionConflictError(
                "durable interaction cannot complete from an incomplete child binding"
            )
        _assert_committed_turn_reusable(
            session,
            interaction,
            turn,
            actor_id=turn.agent_id,
            execution_id=turn.parent_execution_id,
            harness_id=turn.harness_id,
            trace_id=turn.trace_id,
            request_digest=turn.request_digest,
        )
    try:
        validate_interaction_result_binding(session, interaction, requested_outcome)
    except (ValueError, KeyError) as exc:
        raise DurableInteractionConflictError(
            f"durable interaction result conflict: {exc}"
        ) from exc
    if interaction.status is InteractionStatus.COMPLETED:
        if interaction.outcome is not None:
            _validated_protocol_outcome(
                coordinator=interaction.outcome.coordinator,
                now=interaction.outcome.recorded_at,
            )
        same_outcome = (
            interaction.outcome is None
            if requested_outcome is None
            else interaction.outcome is not None
            and interaction.outcome.coordinator == requested_outcome.coordinator
        )
        if not same_outcome:
            raise DurableInteractionConflictError(
                "durable interaction result conflicts with its committed outcome"
            )
        return interaction
    updated = _bumped(
        interaction,
        now=now,
        outcome=requested_outcome,
        status=InteractionStatus.COMPLETED,
        error=None,
    )
    session.durable_interactions[interaction_id] = updated
    session.updated_at = now
    return updated


def mark_durable_interaction_resumed(
    session: RuntimeSession,
    *,
    interaction_id: str,
    recovered_from_turn_index: int,
    now: datetime,
) -> DurableInteraction:
    """Set the recovery marker when an interaction is resumed from durable state.

    Idempotent: if the marker is already at ``recovered_from_turn_index`` the
    interaction is returned unchanged (no spurious version bump on replay).
    """

    interaction = _require(session, interaction_id)
    if interaction.recovered_from_turn_index == recovered_from_turn_index:
        return interaction
    updated = _bumped(
        interaction,
        now=now,
        recovered_from_turn_index=recovered_from_turn_index,
    )
    session.durable_interactions[interaction_id] = updated
    session.updated_at = now
    return updated


def fail_durable_interaction(
    session: RuntimeSession,
    *,
    interaction_id: str,
    error: str,
    now: datetime,
) -> DurableInteraction:
    """Persist conservative failure without exposing a raw success transition."""

    interaction = _require(session, interaction_id)
    if interaction.status is InteractionStatus.COMPLETED:
        raise DurableInteractionConflictError(
            "completed durable interaction cannot be overwritten as failed"
        )
    if interaction.status is InteractionStatus.FAILED:
        if interaction.error != error:
            raise DurableInteractionConflictError(
                "durable interaction failure conflicts with its recorded error"
            )
        return interaction
    updated = _bumped(
        interaction,
        now=now,
        status=InteractionStatus.FAILED,
        error=error,
    )
    session.durable_interactions[interaction_id] = updated
    session.updated_at = now
    return updated


__all__ = [
    "DurableInteractionConflictError",
    "admit_durable_child_execution",
    "child_result_content",
    "commit_durable_interaction_result",
    "fail_durable_interaction",
    "mark_durable_interaction_resumed",
    "start_durable_interaction",
]
