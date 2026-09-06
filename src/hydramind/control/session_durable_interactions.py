"""Control-owned durable interaction state bookkeeping.

Pure helpers that mutate a ``RuntimeSession`` in place, mirroring
``session_interactions.py``. They are invoked ONLY by ``SessionService`` (the
single writer). Each mutation bumps the ``DurableInteraction.version`` append
counter and is idempotent-friendly: re-recording the same logical turn /
message / outcome does not double-append.

The durable aggregate is the authoritative source of truth (full message
content); the ``InteractionLogRecord`` projection is unaffected.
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
from hydramind.control.gate_contracts import (
    GateDisposition,
    GateResult,
    GateVerdict,
)
from hydramind.control.interaction_result_binding import validate_interaction_result_binding
from hydramind.control.interaction_state import (
    DurableInteraction,
    DurableInteractionKind,
    DurableMessage,
    DurableProtocolOutcome,
    DurableTurn,
    durable_interaction_id,
)
from hydramind.control.models import RuntimeSession
from hydramind.control.states import AttemptStatus
from hydramind.kernel.contracts import (
    InteractionStatus,
    MessageRole,
    TurnStatus,
)
from hydramind.mas.protocol_outcomes import CoordinatorOutcome, VoteOutcome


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

    existing = session.durable_interactions.get(interaction_id)
    if existing is not None:
        _assert_interaction_binding(
            existing,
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
    interaction = DurableInteraction(
        id=interaction_id,
        session_id=session.id,
        node_key=node_key,
        execution_id=execution_id,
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
        or gate_result.verdict not in {GateVerdict.PASS, GateVerdict.NO_GATE_REQUIRED}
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
    message = interaction.message_by_id(f"msg-{interaction.id}-{turn.turn_index}-{turn.agent_id}")
    if (
        message is None
        or message.interaction_id != interaction.id
        or message.turn_index != turn.turn_index
        or message.sender != turn.agent_id
        or message.role is not MessageRole.AGENT
        or message.content != _child_result_content(outcome)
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

    interaction = session.durable_interactions.get(interaction_id)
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
) -> tuple[DurableInteraction, bool]:
    """Atomically retain child outcome/GateResult and its authoritative result."""

    interaction = _require(session, interaction_id)
    turn = interaction.turn_by_index(turn_index)
    if turn is None:
        raise DurableInteractionConflictError(
            f"child turn {interaction_id!r}:{turn_index} is missing"
        )
    if turn.admitted_outcome_digest is not None:
        expected_message = _child_result_content(outcome)
        message = interaction.message_by_id(f"msg-{interaction_id}-{turn_index}-{turn.agent_id}")
        exact = (
            turn.admitted_outcome_digest == outcome_digest
            and turn.admitted_outcome == outcome
            and turn.committed_gate_result == gate_result
            and (
                turn.status is not TurnStatus.COMPLETED
                or (message is not None and message.content == expected_message)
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
        and gate_result.verdict
        in {
            GateVerdict.PASS,
            GateVerdict.NO_GATE_REQUIRED,
        }
        and outcome.failure is FailureCategory.NONE
        and proposal.kind is ProposedTransitionKind.COMPLETE
    )
    failed = gate_result.verdict is GateVerdict.BLOCK or (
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
        content = _child_result_content(outcome)
        message = DurableMessage(
            id=f"msg-{interaction_id}-{turn_index}-{turn.agent_id}",
            interaction_id=interaction_id,
            turn_index=turn_index,
            sender=turn.agent_id,
            role=MessageRole.AGENT,
            content=content,
            created_at=now,
        )
        messages = (*messages, message)
    updated = _bumped(
        interaction,
        now=now,
        turns=turns,
        messages=messages,
    )
    session.durable_interactions[interaction_id] = updated
    session.updated_at = now
    return updated, True


def _child_result_content(outcome: ExecutionEpisodeOutcome) -> str:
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
    return interaction


def _validated_protocol_outcome(
    *,
    vote: VoteOutcome | None,
    coordinator: CoordinatorOutcome | None,
    now: datetime,
) -> DurableProtocolOutcome | None:
    if vote is None and coordinator is None:
        return None
    try:
        return DurableProtocolOutcome.model_validate_json(
            json.dumps(
                {
                    "vote": None if vote is None else vote.model_dump(mode="python"),
                    "coordinator": None
                    if coordinator is None
                    else coordinator.model_dump(mode="python"),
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
    vote: VoteOutcome | None = None,
    coordinator: CoordinatorOutcome | None = None,
    now: datetime,
) -> DurableInteraction:
    """Atomically complete a team only from fully gated child facts."""

    interaction = _require(session, interaction_id)
    if (
        interaction.session_id != session.id
        or interaction.id != interaction_id
        or interaction.id != durable_interaction_id(session.id, interaction.node_key)
    ):
        raise DurableInteractionConflictError("durable interaction result identity conflicts")
    if vote is not None and coordinator is not None:
        raise DurableInteractionConflictError(
            "durable interaction result cannot contain vote and coordinator outcomes"
        )
    requested_outcome = _validated_protocol_outcome(vote=vote, coordinator=coordinator, now=now)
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
    if (
        not interaction.member_ids
        or not ordered_turns
        or tuple(turn.turn_index for turn in ordered_turns) != tuple(range(len(ordered_turns)))
        or {turn.agent_id for turn in ordered_turns} != set(interaction.member_ids)
        or len(interaction.messages) != len(ordered_turns)
    ):
        raise DurableInteractionConflictError(
            "durable interaction cannot complete before every declared member turn"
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
                vote=interaction.outcome.vote,
                coordinator=interaction.outcome.coordinator,
                now=interaction.outcome.recorded_at,
            )
        same_outcome = (
            interaction.outcome is None
            if requested_outcome is None
            else interaction.outcome is not None
            and interaction.outcome.vote == requested_outcome.vote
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
    "commit_durable_interaction_result",
    "fail_durable_interaction",
    "mark_durable_interaction_resumed",
    "start_durable_interaction",
]
