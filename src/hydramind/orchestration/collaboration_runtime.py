"""Ephemeral native team interaction runtime for orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hydramind.control.interaction_state import (
    DurableInteraction,
    durable_message_id,
    protocol_facts,
)
from hydramind.harness.base import Message
from hydramind.mas import (
    ORCHESTRATOR_ACTOR_ID,
    AgentSpec,
    CollaborationTopology,
    TeamSpec,
    require_executed_team,
)
from hydramind.mas.coordination_decision import (
    CoordinationAssignment,
    coordination_decision_digest,
    parse_coordination_decision,
)
from hydramind.mas.protocol_semantics import (
    COMPLETED,
    DecisionFact,
    MessageFact,
    ProtocolFacts,
    TurnFact,
    enabled_slots,
    reply_target,
)
from hydramind.orchestration.collaboration_interaction import (
    harness_message_from_interaction,
    orchestrator_seed_message,
    team_turn_detail,
)


@dataclass(frozen=True)
class NativeTeamScheduledTurn:
    """One enabled turn ready for execution: a roster sub-agent or the orchestrator."""

    actor: AgentSpec
    turn_index: int
    turn_detail: dict[str, Any]
    seed_messages: tuple[Message, ...]
    is_orchestrator_turn: bool
    workspace_id: str | None


class NativeTeamInteractionRuntime:
    """Advance one team interaction over its facts view (PLAN-20260809-001 WP4a/WP4b).

    The runtime holds the same frozen facts Control records and asks
    ``hydramind.mas.protocol_semantics`` ONCE per step who is enabled; it never
    derives an actor itself. A multi-element enabled set (BROADCAST) is
    resolved by declared order — a scheduling choice, not a rule (ruling D2).
    Autonomous orchestration (ADR-0013) advances only through the recorded
    ``assign``/``conclude`` facts the orchestrator's own turns produce;
    ``orchestrator`` is that actor's spec (reserved id ``ORCHESTRATOR_ACTOR_ID``).

    Visibility is a private orchestration rule (ruling D3): the orchestrator
    reads every committed message; a sub-agent reads exactly the orchestrator
    message carrying the ``assign`` that admits it plus that assign's
    ``context_refs`` originals, verbatim and in order; PIPELINE members read
    their predecessors; BROADCAST members read nothing. Message ids
    follow Control's ``durable_message_id`` so refs resolve identically on resume;
    the orchestrator's seed shows each id as a header line so its ``context_refs``
    can name it (WP4d, R8).
    """

    def __init__(
        self,
        *,
        team: TeamSpec,
        interaction_id: str,
        facts: ProtocolFacts | None = None,
        orchestrator: AgentSpec | None = None,
    ) -> None:
        require_executed_team(team)
        facts = ProtocolFacts() if facts is None else facts
        self._team = team
        self._members = tuple(member.id for member in team.members)
        self._actors_by_id = {member.id: member for member in team.members}
        self._interaction_id = interaction_id
        self._workspace_id = team.workspace.id if team.workspace is not None else None
        self._autonomous = team.protocol.orchestration == "autonomous"
        if self._autonomous:
            if orchestrator is None or orchestrator.id != ORCHESTRATOR_ACTOR_ID:
                raise ValueError(
                    "autonomous orchestration requires the orchestrator's AgentSpec "
                    f"under the reserved id {ORCHESTRATOR_ACTOR_ID!r}"
                )
            self._actors_by_id[ORCHESTRATOR_ACTOR_ID] = orchestrator
        elif facts.decisions:
            raise ValueError("declared recipes carry no coordination decisions")
        self._order = tuple(self._actors_by_id)
        self._facts = facts

    @classmethod
    def seed_from_durable(
        cls,
        *,
        team: TeamSpec,
        interaction: DurableInteraction,
        orchestrator: AgentSpec | None = None,
    ) -> NativeTeamInteractionRuntime:
        """Reconstruct the runtime from a durable interaction (S5b resume).

        Only COMPLETED durable turns (their authoritative messages, and the
        decisions they produced) are reloaded, so the same protocol functions
        resolve the exact pending operation — the assigned sub-agent, the
        orchestrator's next turn, or nothing after a committed ``conclude`` —
        and already-completed turns are never re-run.
        """

        runtime = cls(team=team, interaction_id=interaction.id, orchestrator=orchestrator)
        durable = protocol_facts(interaction)
        completed = frozenset(turn.turn_index for turn in durable.turns if turn.status == COMPLETED)
        for turn in durable.turns:
            if turn.turn_index in completed and turn.agent_id not in runtime._actors_by_id:
                raise ValueError(
                    f"durable turn agent_id {turn.agent_id!r} is not a current "
                    f"team actor; cannot reconstruct interaction {interaction.id!r}"
                )
        runtime._facts = ProtocolFacts(
            turns=tuple(t for t in durable.turns if t.turn_index in completed),
            messages=tuple(m for m in durable.messages if m.turn_index in completed),
            decisions=tuple(d for d in durable.decisions if d.producer_turn_index in completed),
        )
        return runtime

    @property
    def completed_turn_count(self) -> int:
        return len(self._facts.turns)

    @property
    def interaction_id(self) -> str:
        return self._interaction_id

    @property
    def workspace_id(self) -> str | None:
        return self._workspace_id

    @property
    def facts(self) -> ProtocolFacts:
        return self._facts

    @property
    def decisions(self) -> tuple[DecisionFact, ...]:
        return self._facts.decisions

    def actor_role(self, actor_id: str) -> str:
        """The declared role of a roster member or of the orchestrator."""

        return self._actors_by_id[actor_id].role

    def next_turn(self) -> NativeTeamScheduledTurn | None:
        enabled = enabled_slots(self._team.protocol, self._members, self._facts)
        actor_id = next((actor for actor in self._order if actor in enabled), None)
        if actor_id is None:
            return None
        # Store position of the next committed turn, not a protocol parameter.
        turn_index = len(self._facts.turns)
        actor = self._actors_by_id[actor_id]
        is_orchestrator_turn = actor_id == ORCHESTRATOR_ACTOR_ID
        render = orchestrator_seed_message if is_orchestrator_turn else harness_message_from_interaction
        return NativeTeamScheduledTurn(
            actor=actor,
            turn_index=turn_index,
            turn_detail=team_turn_detail(
                team=self._team,
                member=actor,
                turn_index=turn_index,
                interaction_id=self._interaction_id,
                workspace_id=self._workspace_id,
            ),
            seed_messages=tuple(
                render(message) for message in self._visible_messages(actor_id, turn_index)
            ),
            is_orchestrator_turn=is_orchestrator_turn,
            workspace_id=self._workspace_id,
        )

    def _visible_messages(self, actor: str, turn_index: int) -> tuple[MessageFact, ...]:
        """What the enabled actor may read (private visibility rule, ruling D3)."""

        protocol = self._team.protocol
        match (protocol.orchestration, protocol.topology):
            case ("autonomous", _):
                if actor == ORCHESTRATOR_ACTOR_ID:
                    return self._facts.messages
                assign_id = reply_target(protocol, self._facts, turn_index, actor)
                if assign_id is None:
                    raise RuntimeError(
                        f"no recorded assignment admits {actor!r} at turn {turn_index}"
                    )
                by_id = {message.id: message for message in self._facts.messages}
                assign = by_id[assign_id]
                decision = next(
                    d
                    for d in self._facts.decisions
                    if (d.producer_turn_index, d.producer_agent_id) == (assign.turn_index, assign.sender)
                )
                visible: list[MessageFact] = []
                for message_id in (assign_id, *decision.context_refs):
                    message = by_id.get(message_id)
                    if message is None:
                        # Control validated every ref at the orchestrator's commit; a
                        # missing one here is a corrupt mirror, never a reason to relay
                        # something else instead.
                        raise RuntimeError(
                            f"assignment at turn {assign.turn_index} relays "
                            f"{message_id!r}, which is not a committed message of this interaction"
                        )
                    visible.append(message)
                return tuple(visible)
            case (_, CollaborationTopology.PIPELINE):
                return self._facts.messages
            case _:
                return ()

    def record_message(
        self,
        *,
        scheduled_turn: NativeTeamScheduledTurn,
        content: str,
    ) -> None:
        turn_index = scheduled_turn.turn_index
        actor = scheduled_turn.actor
        decisions = self._facts.decisions
        if scheduled_turn.is_orchestrator_turn:
            # Control has already refused to commit an orchestrator turn without an
            # admissible decision; this mirror keeps the in-memory loop honest.
            decision = parse_coordination_decision(content)
            if decision is None:
                raise RuntimeError(
                    f"orchestrator produced no admissible decision at turn {turn_index}"
                )
            assignment = decision if isinstance(decision, CoordinationAssignment) else None
            decisions = (
                *decisions,
                DecisionFact(
                    producer_turn_index=turn_index,
                    producer_agent_id=actor.id,
                    kind=decision.kind,
                    target=None if assignment is None else assignment.target,
                    context_refs=() if assignment is None else assignment.context_refs,
                    digest=coordination_decision_digest(decision),
                ),
            )
        self._facts = ProtocolFacts(
            turns=(*self._facts.turns, TurnFact(turn_index, actor.id, COMPLETED, None)),
            messages=(
                *self._facts.messages,
                MessageFact(
                    durable_message_id(self._interaction_id, turn_index, actor.id),
                    actor.id,
                    turn_index,
                    content,
                ),
            ),
            decisions=decisions,
        )


__all__ = ["NativeTeamInteractionRuntime", "NativeTeamScheduledTurn"]
