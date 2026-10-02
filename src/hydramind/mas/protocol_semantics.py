"""Pure protocol semantics of the executed native MAS recipes (PLAN-20260809-001 WP4a/WP4b).

One function per concern, each a ``match`` on the admitted protocol's
``(orchestration, topology)`` or aggregation. Inputs are the admitted protocol's
field values (``CollaborationProtocol``, the declared roster ids) plus a neutral
frozen facts view; no stateful type enters — not ``DurableInteraction``, not
``SessionService``. Orchestration proposes the next actor with these functions
and Control checks the proposal with the same functions over the same facts.

The facts view is a store-neutral projection of one interaction:

* ``TurnFact(turn_index, agent_id, status, outcome_digest)`` — ``turn_index`` is the
  store sequence number of the turn; the protocol never does arithmetic on it.
* ``MessageFact(id, sender, turn_index, content)`` — a committed message.
* ``DecisionFact(producer_turn_index, producer_agent_id, kind, target,
  context_refs, digest)`` — one recorded ``assign``/``conclude``.

Declared orchestration: BROADCAST enables every roster member that has not
acted, PIPELINE enables the first such member in declared order.
Autonomous orchestration (ADR-0013): the session orchestrator — the reserved
actor ``ORCHESTRATOR_ACTOR_ID``, never a roster member — is enabled until it
assigns, the assigned sub-agent until it answers, the orchestrator again once
the answer is committed, and nobody after ``conclude``. An ``assign`` is
*consumed* when its target has a COMPLETED turn whose derived reply target is
that assign's message (never a turn-index offset). Callers pick from a
multi-element enabled set themselves.
"""

from __future__ import annotations

from typing import NamedTuple

from hydramind.mas.contracts import (
    ORCHESTRATOR_ACTOR_ID,
    AggregationStrategy,
    CollaborationProtocol,
    CollaborationTopology,
)
from hydramind.mas.coordination_decision import (
    CoordinationAssignment,
    CoordinationDecision,
)

COMPLETED = "completed"
"""Status value of a turn that counts as acted (store-neutral spelling)."""


class TurnFact(NamedTuple):
    turn_index: int
    agent_id: str
    status: str
    outcome_digest: str | None


class MessageFact(NamedTuple):
    id: str
    sender: str
    turn_index: int
    content: str


class DecisionFact(NamedTuple):
    producer_turn_index: int
    producer_agent_id: str
    kind: str
    target: str | None
    context_refs: tuple[str, ...]
    digest: str


class ProtocolFacts(NamedTuple):
    """Frozen facts view of one interaction, in store order."""

    turns: tuple[TurnFact, ...] = ()
    messages: tuple[MessageFact, ...] = ()
    decisions: tuple[DecisionFact, ...] = ()


def _acted(facts: ProtocolFacts) -> frozenset[str]:
    return frozenset(turn.agent_id for turn in facts.turns if turn.status == COMPLETED)


def _autonomous(protocol: CollaborationProtocol) -> bool:
    return protocol.orchestration == "autonomous"


def _latest(facts: ProtocolFacts) -> DecisionFact | None:
    return facts.decisions[-1] if facts.decisions else None


def _producer_message(facts: ProtocolFacts, decision: DecisionFact) -> MessageFact | None:
    for message in facts.messages:
        if (
            message.turn_index == decision.producer_turn_index
            and message.sender == decision.producer_agent_id
        ):
            return message
    return None


def _consumed(protocol: CollaborationProtocol, facts: ProtocolFacts, assign: DecisionFact) -> bool:
    """The target answered: a COMPLETED target turn whose reply target is this assign."""

    message = _producer_message(facts, assign)
    return message is not None and any(
        turn.status == COMPLETED
        and turn.agent_id == assign.target
        and reply_target(protocol, facts, turn.turn_index, turn.agent_id) == message.id
        for turn in facts.turns
    )


def reply_target(
    protocol: CollaborationProtocol,
    facts: ProtocolFacts,
    turn_index: int,
    agent_id: str,
) -> str | None:
    """The message id the turn at ``turn_index`` by ``agent_id`` answers.

    Autonomous orchestration: a sub-agent turn answers the latest recorded
    ``assign`` that precedes it, names it and has not been answered by an
    earlier COMPLETED turn of that sub-agent; the orchestrator's own turns
    answer nothing. Declared recipes carry no reply edge.
    """

    if not _autonomous(protocol) or agent_id == ORCHESTRATOR_ACTOR_ID:
        return None
    for decision in reversed(facts.decisions):
        if decision.producer_turn_index >= turn_index:
            continue
        if decision.kind != "assign" or decision.target != agent_id:
            return None
        answered = any(
            turn.status == COMPLETED
            and turn.agent_id == agent_id
            and decision.producer_turn_index < turn.turn_index < turn_index
            for turn in facts.turns
        )
        if answered:
            return None
        message = _producer_message(facts, decision)
        return None if message is None else message.id
    return None


def enabled_slots(
    protocol: CollaborationProtocol,
    members: tuple[str, ...],
    facts: ProtocolFacts,
) -> frozenset[str]:
    """The actor ids the protocol enables to act next; empty when nothing is enabled."""

    match (protocol.orchestration, protocol.topology):
        case ("autonomous", _):
            latest = _latest(facts)
            if latest is None:
                return frozenset({ORCHESTRATOR_ACTOR_ID})
            if latest.kind == "conclude":
                return frozenset()
            if latest.target is None or latest.target not in members:
                raise ValueError(
                    f"recorded assignment names {latest.target!r}, which is not a declared member"
                )
            if _consumed(protocol, facts, latest):
                return frozenset({ORCHESTRATOR_ACTOR_ID})
            return frozenset({latest.target})
        case (_, CollaborationTopology.PIPELINE):
            acted = _acted(facts)
            return frozenset([member for member in members if member not in acted][:1])
        case _:
            acted = _acted(facts)
            return frozenset(member for member in members if member not in acted)


def admissible_decision(
    protocol: CollaborationProtocol,
    members: tuple[str, ...],
    facts: ProtocolFacts,
    producer_agent_id: str,
    decision: CoordinationDecision,
) -> tuple[str, ...]:
    """Semantic violations of a decision ``producer_agent_id`` proposes; empty means admissible.

    Binding of the decision to committed content (parse, digest) is the
    caller's integrity concern; this checks only the protocol: the producer is
    the orchestrator of an autonomous team, the interaction is not concluded,
    an ``assign`` names a declared roster member, carries an instruction, and
    relays only committed messages of this interaction.
    """

    if not _autonomous(protocol) or producer_agent_id != ORCHESTRATOR_ACTOR_ID:
        return ("only the orchestrator turn of an autonomous interaction may carry a decision",)
    violations: list[str] = []
    latest = _latest(facts)
    if latest is not None and latest.kind == "conclude":
        violations.append("the interaction is already concluded")
    if isinstance(decision, CoordinationAssignment):
        if not decision.instruction.strip():
            violations.append("the assignment carries no instruction")
        if decision.target == ORCHESTRATOR_ACTOR_ID:
            violations.append("the orchestrator cannot assign itself")
        elif decision.target not in members:
            violations.append(f"assignment target {decision.target!r} is not a declared member")
        committed = frozenset(turn.turn_index for turn in facts.turns if turn.status == COMPLETED)
        relayable = {message.id for message in facts.messages if message.turn_index in committed}
        violations.extend(
            f"context_ref {ref!r} is not a committed message of this interaction"
            for ref in decision.context_refs
            if ref not in relayable
        )
    return tuple(violations)


def is_complete(
    protocol: CollaborationProtocol,
    members: tuple[str, ...],
    facts: ProtocolFacts,
) -> bool:
    """Whether the recorded facts complete the interaction under the protocol.

    Autonomous: the latest decision is a ``conclude``, no turn follows it and
    nothing is enabled. Declared recipes: every roster member has acted.
    """

    if not _autonomous(protocol):
        return _acted(facts) == frozenset(members)
    latest = _latest(facts)
    return (
        latest is not None
        and latest.kind == "conclude"
        and not any(turn.turn_index > latest.producer_turn_index for turn in facts.turns)
        and not enabled_slots(protocol, members, facts)
    )


def outcome_source(
    protocol: CollaborationProtocol,
    members: tuple[str, ...],
    facts: ProtocolFacts,
) -> tuple[MessageFact, ...]:
    """The committed messages the typed protocol outcome is computed from.

    COORDINATOR_SUMMARY: the orchestrator message carrying the latest
    ``conclude`` (exactly one when it exists). COLLECT has no typed outcome and
    yields nothing. The typed outcome itself stays in
    ``hydramind.mas.protocol_outcomes``.
    """

    match protocol.aggregation:
        case AggregationStrategy.COORDINATOR_SUMMARY:
            latest = _latest(facts)
            if (
                latest is None
                or latest.kind != "conclude"
                or latest.producer_agent_id != ORCHESTRATOR_ACTOR_ID
            ):
                return ()
            message = _producer_message(facts, latest)
            return () if message is None else (message,)
        case _:
            return ()


__all__ = [
    "COMPLETED",
    "DecisionFact",
    "MessageFact",
    "ProtocolFacts",
    "TurnFact",
    "admissible_decision",
    "enabled_slots",
    "is_complete",
    "outcome_source",
    "reply_target",
]
