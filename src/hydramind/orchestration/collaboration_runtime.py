"""Ephemeral native team interaction runtime for orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hydramind.control.interaction_state import (
    CoordinationDecisionKind,
    DurableInteraction,
    durable_message_id,
)
from hydramind.harness.base import Message
from hydramind.kernel import Interaction, InteractionStatus, select_strategy
from hydramind.kernel.contracts import Message as InteractionMessage
from hydramind.kernel.contracts import MessageRole as InteractionMessageRole
from hydramind.kernel.contracts import Turn as InteractionTurn
from hydramind.kernel.contracts import TurnStatus as InteractionTurnStatus
from hydramind.mas import AgentSpec, CollaborationTopology, TeamSpec
from hydramind.orchestration.collaboration_interaction import (
    harness_message_from_interaction,
    team_turn_detail,
)
from hydramind.orchestration.coordination_projection import (
    CoordinationAssignment,
    project_coordination_decision,
)


@dataclass(frozen=True)
class NativeTeamScheduledTurn:
    """One scheduled native team member turn ready for execution."""

    member: AgentSpec
    turn_detail: dict[str, Any]
    seed_messages: tuple[Message, ...]
    is_coordinator_handoff: bool
    workspace_id: str | None
    _turn: InteractionTurn

    @property
    def is_coordinator_turn(self) -> bool:
        """True when this turn's outcome must carry a coordination decision."""

        return self.is_coordinator_handoff


@dataclass(frozen=True)
class RecordedDecision:
    """The loop's view of one recorded coordination decision.

    ``context_refs`` are the committed message ids the coordinator named for
    relay-by-reference (PLAN-20260809-001 WP2b); they are re-read from the
    producer's committed content, never from a stored field.
    """

    producer_turn_index: int
    kind: CoordinationDecisionKind
    target_agent_id: str | None
    context_refs: tuple[str, ...] = ()


class NativeTeamInteractionRuntime:
    """Advance one team interaction.

    Static recipes (BROADCAST / PIPELINE / VOTE) advance through the pure kernel
    scheduler. The centralized adaptive recipe (topology COORDINATOR) advances
    ONLY through the coordinator's recorded decisions (PLAN-20260809-001 WP2a):
    no decision -> the coordinator acts; an unconsumed ``assign`` -> its target
    acts; a consumed ``assign`` -> the coordinator acts again; ``conclude`` ->
    the loop stops. The scheduler is never consulted for the next actor.

    Visibility (WP2b): the coordinator reads every committed message; a worker
    reads exactly the coordinator message carrying the ``assign`` that admits
    it plus the committed messages that ``assign`` names in ``context_refs``,
    verbatim and in the listed order — never a peer's output the coordinator
    did not relay. Message ids follow Control's durable scheme
    (``durable_message_id``) so refs resolve identically in fresh and resumed
    runs.
    """

    def __init__(
        self,
        *,
        team: TeamSpec,
        interaction_id: str,
        seed_turns: tuple[InteractionTurn, ...] = (),
        seed_messages: tuple[InteractionMessage, ...] = (),
        seed_decisions: tuple[RecordedDecision, ...] = (),
    ) -> None:
        self._team = team
        self._members_by_id = {member.id: member for member in team.members}
        self._strategy = select_strategy(team.protocol)
        self._decisions: list[RecordedDecision] = list(seed_decisions)
        # Reconstructing from durable state PRE-SEEDS completed turns/messages so
        # the SAME deterministic scheduler advances to the next not-yet-completed
        # turn (S5b resume). The frozen kernel Interaction is built once, fully,
        # so its _validate_consistency invariant runs over the seeded state and
        # fails loudly if a durable record can't satisfy it.
        self._interaction = Interaction(
            id=interaction_id,
            team_id=team.id,
            member_ids=tuple(self._members_by_id),
            protocol=team.protocol,
            messages=seed_messages,
            turns=seed_turns,
            status=InteractionStatus.RUNNING,
            workspace_id=team.workspace.id if team.workspace is not None else None,
        )
        self._is_coordinator_topology = (
            team.protocol.topology is CollaborationTopology.COORDINATOR
        )
        if self._is_coordinator_topology and team.protocol.coordinator_id is None:
            raise ValueError("coordinator topology requires a coordinator_id")
        if not self._is_coordinator_topology and self._decisions:
            raise ValueError("static recipes carry no coordination decisions")

    @classmethod
    def seed_from_durable(
        cls,
        *,
        team: TeamSpec,
        interaction: DurableInteraction,
    ) -> NativeTeamInteractionRuntime:
        """Reconstruct an in-memory runtime from a durable interaction (S5b).

        Only COMPLETED durable turns (and their authoritative messages) are
        reloaded, so a static recipe's scheduler treats them as already-acted
        and ``next_turn`` returns the NEXT not-yet-completed turn. Already-
        completed turns are NOT re-run (no repeated tool side effects /
        authoritative messages); their messages are reloaded as visible context
        for the remaining members. For the adaptive recipe the Control-recorded
        ``decisions`` are reloaded as well, so the pending operation is read
        from the facts (PLAN-20260809-001 WP2a/WP2b) and never re-derived: a
        fresh attempt after ``assign`` runs exactly the target, after the
        target's commit returns to the coordinator, and after ``conclude``
        commits completion without any child effect.
        """

        members_by_id = {member.id: member for member in team.members}
        completed = sorted(
            (
                turn
                for turn in interaction.turns
                if turn.status is InteractionTurnStatus.COMPLETED
            ),
            key=lambda turn: turn.turn_index,
        )
        seed_turns: list[InteractionTurn] = []
        seed_messages: list[InteractionMessage] = []
        for turn in completed:
            if turn.agent_id not in members_by_id:
                raise ValueError(
                    f"durable turn agent_id {turn.agent_id!r} is not a current "
                    f"team member; cannot reconstruct interaction {interaction.id!r}"
                )
            turn_messages = tuple(
                InteractionMessage(
                    id=message.id,
                    interaction_id=interaction.id,
                    turn_index=message.turn_index,
                    sender=message.sender,
                    role=InteractionMessageRole.AGENT,
                    content=message.content,
                    in_reply_to=message.in_reply_to,
                )
                for message in interaction.messages
                if message.turn_index == turn.turn_index
            )
            seed_messages.extend(turn_messages)
            seed_turns.append(
                InteractionTurn(
                    index=turn.turn_index,
                    agent_id=turn.agent_id,
                    status=InteractionTurnStatus.COMPLETED,
                    message_ids=tuple(m.id for m in turn_messages),
                )
            )
        completed_indices = {turn.index for turn in seed_turns}
        messages_by_id = {message.id: message for message in seed_messages}
        seed_decisions: list[RecordedDecision] = []
        for decision in interaction.decisions:
            if decision.producer_turn_index not in completed_indices:
                continue
            # ``context_refs`` are part of the committed content the fact's
            # digest covers (Control re-checks that binding at admission), so
            # they are re-read from the producer message rather than stored.
            producer = messages_by_id.get(
                durable_message_id(
                    interaction.id, decision.producer_turn_index, decision.producer_agent_id
                )
            )
            parsed = None if producer is None else project_coordination_decision(producer.content)
            seed_decisions.append(
                RecordedDecision(
                    producer_turn_index=decision.producer_turn_index,
                    kind=decision.kind,
                    target_agent_id=decision.target_agent_id,
                    context_refs=(
                        parsed.context_refs
                        if isinstance(parsed, CoordinationAssignment)
                        else ()
                    ),
                )
            )
        return cls(
            team=team,
            interaction_id=interaction.id,
            seed_turns=tuple(seed_turns),
            seed_messages=tuple(seed_messages),
            seed_decisions=tuple(seed_decisions),
        )

    @property
    def completed_turn_count(self) -> int:
        return len(self._interaction.turns)

    @property
    def interaction_id(self) -> str:
        return self._interaction.id

    @property
    def workspace_id(self) -> str | None:
        return self._interaction.workspace_id

    @property
    def decisions(self) -> tuple[RecordedDecision, ...]:
        return tuple(self._decisions)

    def next_turn(self) -> NativeTeamScheduledTurn | None:
        if self._is_coordinator_topology:
            turn = self._next_adaptive_turn()
        else:
            turn = self._strategy.next_turn(self._interaction)
        if turn is None:
            return None
        member = self._members_by_id[turn.agent_id]
        is_coordinator = (
            self._is_coordinator_topology
            and member.id == self._team.protocol.coordinator_id
        )
        if is_coordinator:
            # The hub reads every committed return (WP2a).
            visible = self._interaction.messages
        elif self._is_coordinator_topology:
            # A worker reads only what the coordinator relayed to it (WP2b).
            visible = self._worker_visible_messages(turn)
        else:
            visible = self._strategy.visible_messages(self._interaction, turn)
        return NativeTeamScheduledTurn(
            member=member,
            turn_detail=team_turn_detail(
                team=self._team,
                member=member,
                turn=turn,
                interaction_id=self._interaction.id,
                workspace_id=self._interaction.workspace_id,
            ),
            seed_messages=tuple(
                harness_message_from_interaction(message) for message in visible
            ),
            is_coordinator_handoff=is_coordinator,
            workspace_id=self._interaction.workspace_id,
            _turn=turn,
        )

    def _next_adaptive_turn(self) -> InteractionTurn | None:
        """Derive the next actor from the latest recorded decision only."""

        coordinator = self._team.protocol.coordinator_id
        assert coordinator is not None
        index = len(self._interaction.turns)
        latest = self._decisions[-1] if self._decisions else None
        if latest is None:
            actor = coordinator
        elif latest.kind == "conclude":
            return None
        else:
            target = latest.target_agent_id
            if target is None or target not in self._members_by_id:
                raise RuntimeError(
                    f"recorded assignment names {target!r}, which is not a team member"
                )
            actor = coordinator if self._assign_consumed(latest) else target
        return InteractionTurn(
            index=index,
            agent_id=actor,
            status=InteractionTurnStatus.PENDING,
        )

    def _assign_consumed(self, decision: RecordedDecision) -> bool:
        follower = decision.producer_turn_index + 1
        return any(
            turn.index == follower
            and turn.agent_id == decision.target_agent_id
            and turn.status is InteractionTurnStatus.COMPLETED
            for turn in self._interaction.turns
        )

    def _admitting_assign(self, turn: InteractionTurn) -> RecordedDecision:
        """The unconsumed ``assign`` that admits this worker turn (WP2b)."""

        latest = self._decisions[-1] if self._decisions else None
        if (
            latest is None
            or latest.kind != "assign"
            or latest.target_agent_id != turn.agent_id
            or latest.producer_turn_index + 1 != turn.index
        ):
            raise RuntimeError(
                f"no recorded assignment admits {turn.agent_id!r} at turn {turn.index}"
            )
        return latest

    def _worker_visible_messages(self, turn: InteractionTurn) -> tuple[InteractionMessage, ...]:
        """The assign's coordinator message, then its ``context_refs`` originals in order."""

        assign = self._admitting_assign(turn)
        coordinator = self._team.protocol.coordinator_id
        assert coordinator is not None
        by_id = {message.id: message for message in self._interaction.messages}
        wanted = (
            durable_message_id(self._interaction.id, assign.producer_turn_index, coordinator),
            *assign.context_refs,
        )
        visible: list[InteractionMessage] = []
        for message_id in wanted:
            message = by_id.get(message_id)
            if message is None:
                # Control validated every ref at the coordinator's commit; a
                # missing one here is a corrupt mirror, never a reason to relay
                # something else instead.
                raise RuntimeError(
                    f"assignment at turn {assign.producer_turn_index} relays "
                    f"{message_id!r}, which is not a committed message of this interaction"
                )
            visible.append(message)
        return tuple(visible)

    def record_member_message(
        self,
        *,
        scheduled_turn: NativeTeamScheduledTurn,
        content: str,
    ) -> None:
        turn = scheduled_turn._turn
        member = scheduled_turn.member
        in_reply_to: str | None = None
        if scheduled_turn.is_coordinator_turn:
            # Control has already refused to commit a coordinator turn without an
            # admissible decision; this mirror keeps the in-memory loop honest.
            decision = project_coordination_decision(content)
            if decision is None:
                raise RuntimeError(
                    f"coordinator {member.id!r} produced no admissible decision at "
                    f"turn {turn.index}"
                )
            if isinstance(decision, CoordinationAssignment):
                recorded = RecordedDecision(
                    producer_turn_index=turn.index,
                    kind=decision.kind,
                    target_agent_id=decision.target,
                    context_refs=decision.context_refs,
                )
            else:
                recorded = RecordedDecision(
                    producer_turn_index=turn.index, kind=decision.kind, target_agent_id=None
                )
            self._decisions.append(recorded)
        elif self._is_coordinator_topology:
            # Mirror of Control's return edge: the worker answers the assign.
            assign = self._admitting_assign(turn)
            coordinator = self._team.protocol.coordinator_id
            assert coordinator is not None
            in_reply_to = durable_message_id(
                self._interaction.id, assign.producer_turn_index, coordinator
            )
        produced = InteractionMessage(
            id=durable_message_id(self._interaction.id, turn.index, member.id),
            interaction_id=self._interaction.id,
            turn_index=turn.index,
            sender=member.id,
            role=InteractionMessageRole.AGENT,
            content=content,
            in_reply_to=in_reply_to,
        )
        completed = InteractionTurn(
            index=turn.index,
            agent_id=member.id,
            status=InteractionTurnStatus.COMPLETED,
            message_ids=(produced.id,),
        )
        self._interaction = self._interaction.model_copy(
            update={
                "messages": (*self._interaction.messages, produced),
                "turns": (*self._interaction.turns, completed),
            }
        )


__all__ = ["NativeTeamInteractionRuntime", "NativeTeamScheduledTurn", "RecordedDecision"]
