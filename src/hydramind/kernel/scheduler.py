"""Pure message-driven scheduler seam for native-agent interactions (ADR-0007).

``select_next_turn`` decides which agent acts next from the interaction's
``CollaborationProtocol`` and the turns taken so far. The dispatch table below is
lock-step with the executed envelope in ``hydramind.mas.capability`` so the
scheduler and the dead-surface freeze share a single executed-capability source
of truth and fail loudly for anything else. Pure: no harness, control, or runtime.
"""

from __future__ import annotations

from typing import Protocol

from hydramind.kernel.contracts import Interaction, Message, Turn, TurnStatus
from hydramind.mas import (
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    UnexecutedProtocolError,
    executed_protocol_violations,
)


class SchedulingStrategy(Protocol):
    """Decides the next acting turn AND what that turn may read.

    ``next_turn`` selects who acts next; ``visible_messages`` declares the prior
    interaction messages the acting turn may read. Topology behaviour is
    type-directed by the strategy object (ADR-0007) — callers never sniff a
    topology string to decide either question.
    """

    def next_turn(self, interaction: Interaction) -> Turn | None: ...

    def visible_messages(
        self, interaction: Interaction, turn: Turn
    ) -> tuple[Message, ...]: ...


def _next_unacted_turn(interaction: Interaction) -> Turn | None:
    """Return a PENDING turn for the first member that has not yet acted, in order."""

    acted = set(interaction.acted_agent_ids())
    for member_id in interaction.member_ids:
        if member_id not in acted:
            return Turn(
                index=len(interaction.turns),
                agent_id=member_id,
                status=TurnStatus.PENDING,
            )
    return None


class BroadcastStrategy:
    """TEAM/BROADCAST: every member acts once, in declared order, independently.

    Members are isolated: the acting turn reads no peer messages.
    """

    def next_turn(self, interaction: Interaction) -> Turn | None:
        return _next_unacted_turn(interaction)

    def visible_messages(
        self, interaction: Interaction, turn: Turn
    ) -> tuple[Message, ...]:
        return ()


class PipelineStrategy:
    """TEAM/PIPELINE: members act once in declared order; member N reads members 1..N-1.

    The acting turn reads the accumulated prior-turn messages, so each member
    builds on its predecessor's output — the defining behavioural difference from
    BROADCAST.
    """

    def next_turn(self, interaction: Interaction) -> Turn | None:
        return _next_unacted_turn(interaction)

    def visible_messages(
        self, interaction: Interaction, turn: Turn
    ) -> tuple[Message, ...]:
        return interaction.messages


class AdaptiveRecipeError(RuntimeError):
    """The scheduler was asked to pick an actor for a coordinator-driven recipe."""


def _adaptive_next_turn(interaction: Interaction) -> Turn | None:
    raise AdaptiveRecipeError(
        f"{interaction.protocol.mode.value}/{interaction.protocol.topology.value}: "
        "the next actor is the coordinator's recorded decision (Control), not the "
        "scheduler (PLAN-20260809-001 WP2a)"
    )


class CoordinatorStrategy:
    """TEAM/COORDINATOR: the centralized adaptive recipe driven by the Coordinator Agent.

    Since PLAN-20260809-001 WP2a the scheduler does NOT pick actors here: the
    next actor is derived from the coordinator's recorded ``assign``/``conclude``
    decision (``NativeTeamInteractionRuntime`` / Control admission), so
    ``next_turn`` fails closed. The scheduler's visibility boundary is: the
    coordinator reads ALL committed messages; a worker is granted nothing by
    the scheduler — whatever it reads (its ``assign`` and that assign's
    ``context_refs`` originals) is relayed by the coordinator's recorded
    decision (WP2b), never by member order or transcript position.
    """

    def next_turn(self, interaction: Interaction) -> Turn | None:
        return _adaptive_next_turn(interaction)

    def visible_messages(
        self, interaction: Interaction, turn: Turn
    ) -> tuple[Message, ...]:
        if turn.agent_id == interaction.protocol.coordinator_id:
            return interaction.messages
        return ()


class VoteStrategy:
    """VOTE/BROADCAST: each member votes once, independently.

    Every member acts exactly once (``_next_unacted_turn``) and reads NO peer
    messages — voters are independent so they do not see each other's votes before
    voting. The deterministic tally over the votes happens at aggregation.
    """

    def next_turn(self, interaction: Interaction) -> Turn | None:
        return _next_unacted_turn(interaction)

    def visible_messages(
        self, interaction: Interaction, turn: Turn
    ) -> tuple[Message, ...]:
        return ()


# ``CollaborationMode.DELEGATION`` has no strategy and no dispatch entry: it was
# the same hub-and-spoke recipe under a second label and left the executed
# envelope with PLAN-20260809-001 WP2b (D1-a), the way DEBATE did in WP1.
_STRATEGIES: dict[
    tuple[CollaborationMode, CollaborationTopology], SchedulingStrategy
] = {
    (CollaborationMode.TEAM, CollaborationTopology.BROADCAST): BroadcastStrategy(),
    (CollaborationMode.TEAM, CollaborationTopology.PIPELINE): PipelineStrategy(),
    (CollaborationMode.TEAM, CollaborationTopology.COORDINATOR): CoordinatorStrategy(),
    (CollaborationMode.VOTE, CollaborationTopology.BROADCAST): VoteStrategy(),
}


def select_strategy(protocol: CollaborationProtocol) -> SchedulingStrategy:
    """Return the scheduling strategy for a protocol, failing closed if unexecuted.

    The freeze predicate is the single source of truth: any value outside the
    executed envelope raises ``UnexecutedProtocolError`` rather than silently
    scheduling a flat fan-out.
    """

    violations = executed_protocol_violations(protocol)
    if violations:
        raise UnexecutedProtocolError(violations)
    key = (protocol.mode, protocol.topology)
    strategy = _STRATEGIES.get(key)
    if strategy is None:
        raise UnexecutedProtocolError(
            (f"no scheduling strategy for mode/topology {key}",)
        )
    return strategy


def select_next_turn(interaction: Interaction) -> Turn | None:
    """Return the next turn to execute, or None when the interaction is complete.

    Raises ``AdaptiveRecipeError`` for the coordinator-driven recipe: its
    next actor is never a scheduler decision.
    """

    return select_strategy(interaction.protocol).next_turn(interaction)
