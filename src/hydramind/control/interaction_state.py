"""Durable, control-owned native MAS interaction state.

This module is the AUTHORITATIVE durable form of native MAS interaction state,
distinct from the :class:`InteractionLogRecord` projection in ``models.py``:

- ``InteractionLogRecord`` is an append-only PROJECTION carrying only a bounded
  ``content_preview`` (max 512 chars). It is NOT authoritative durable state.
- The aggregates here are the durable, control-owned source of truth: full
  authoritative message content, turn status, a version/append sequence, and a
  recovery marker. They are persisted on ``RuntimeSession`` and mutated ONLY by
  ``SessionService`` (single-writer rule, AGENTS.md §3).

Child execution claims, outcome evidence, GateResult, and authoritative
messages are stored on these aggregates. Protocol semantics (who is enabled,
what a turn answers, when the interaction is complete) live in
``hydramind.mas.protocol_semantics`` and read these facts through
:func:`protocol_facts` (PLAN-20260809-001 WP4a); Control never derives them.

PLAN-20260809-001 WP2a adds the single coordination fact of autonomous
orchestration (ADR-0013): ``DurableCoordinationDecision``, appended to
``DurableInteraction.decisions`` by Control in the SAME atomic commit as the
orchestrator turn that produced it. The fact is parsed from the orchestrator's
committed message content with ``parse_coordination_decision``
(``hydramind.mas.coordination_decision``) and bound to its producer through
``producer_outcome_digest`` and ``decision_digest``. Consumption of an
``assign`` is never stored: it is derived by ``mas`` from the target's
COMPLETED answer. The sub-agent's return edge (WP2b) is likewise derived: its
``DurableMessage.in_reply_to`` is the id of the orchestrator message that
carried the consumed ``assign`` (``durable_message_id``); the stored copy is an
integrity check, not a source.

Protocol outcomes reuse the S3b typed contract
(``hydramind.mas.protocol_outcomes``) as the payload — the outcome logic is not
duplicated here.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.gate_contracts import (
    BUILTIN_NO_GATE_POLICY,
    GateResult,
    NodeGatePolicy,
)
from hydramind.mas.coordination_decision import (
    COORDINATION_ASSIGNMENT_KEY,
    COORDINATION_CONCLUDE_KEY,
    CoordinationAssignment,
    CoordinationConclusion,
    CoordinationDecision,
    CoordinationDecisionKind,
    canonical_coordination_decision,
    coordination_decision_digest,
    parse_coordination_decision,
)
from hydramind.mas.protocol_outcomes import CoordinatorOutcome
from hydramind.mas.protocol_semantics import (
    DecisionFact,
    MessageFact,
    ProtocolFacts,
    TurnFact,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MessageRole(StrEnum):
    """Origin role of an interaction message."""

    SYSTEM = "system"
    USER = "user"
    AGENT = "agent"


class TurnStatus(StrEnum):
    """Lifecycle of a single child-episode occurrence."""

    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


class InteractionStatus(StrEnum):
    """Lifecycle of a durable interaction."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


DurableInteractionKind = Literal["subagent", "team"]


class DurableMessage(BaseModel):
    """Authoritative durable record for one interaction message.

    Unlike the ``InteractionLogRecord`` projection (which keeps only a bounded
    ``content_preview``), ``content`` here is the FULL authoritative message
    content.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    interaction_id: str
    turn_index: int = Field(ge=0)
    sender: str
    role: MessageRole = MessageRole.AGENT
    content: str = ""
    in_reply_to: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)


class DurableTurn(BaseModel):
    """Authoritative durable record for one child-episode occurrence."""

    model_config = ConfigDict(frozen=True)

    id: str
    interaction_id: str
    turn_index: int = Field(ge=0)
    agent_id: str
    attempt_id: str | None = None
    parent_execution_id: str | None = None
    harness_id: str | None = None
    trace_id: str | None = None
    request_digest: str | None = None
    gate_policy: NodeGatePolicy = BUILTIN_NO_GATE_POLICY
    admitted_outcome_digest: str | None = None
    admitted_outcome: ExecutionEpisodeOutcome | None = None
    committed_gate_result: GateResult | None = None
    status: TurnStatus = TurnStatus.PENDING
    created_at: datetime = Field(default_factory=_utc_now)
    completed_at: datetime | None = None
    turn_lease_token: str | None = None
    turn_lease_owner: str | None = None
    turn_lease_expires_at: datetime | None = None
    last_heartbeat_at: datetime | None = None


class DurableProtocolOutcome(BaseModel):
    """Typed durable wrapper for the coordinator protocol outcome.

    Reuses the S3b typed outcome as the payload (no duplicate logic); an
    interaction with a typed outcome carries exactly one ``coordinator``.
    """

    model_config = ConfigDict(frozen=True)

    coordinator: CoordinatorOutcome | None = None
    recorded_at: datetime = Field(default_factory=_utc_now)


class DurableCoordinationDecision(BaseModel):
    """The single durable coordination fact of an autonomous team interaction.

    Written ONLY by Control, in the same atomic commit as the orchestrator turn
    ``producer_turn_index`` whose committed message content it was parsed from.
    ``producer_outcome_digest`` equals that turn's ``admitted_outcome_digest``;
    ``decision_digest`` is :func:`coordination_decision_digest` of the parsed
    decision, so a stored fact that no longer matches its producer's committed
    content is rejected (PLAN-20260809-001 WP0R R-08). ``target_agent_id`` is a
    declared roster member for ``assign`` and ``None`` for ``conclude``;
    ``context_refs`` are the committed message ids an ``assign`` relays to its
    target (WP4a, ruling D4: the same fact, already covered by the digest).
    """

    model_config = ConfigDict(frozen=True)

    id: str
    interaction_id: str
    producer_turn_index: int = Field(ge=0)
    producer_agent_id: str
    producer_outcome_digest: str
    kind: CoordinationDecisionKind
    target_agent_id: str | None = None
    context_refs: tuple[str, ...] = ()
    decision_digest: str
    recorded_at: datetime = Field(default_factory=_utc_now)


class DurableInteraction(BaseModel):
    """Authoritative, durable, control-owned native MAS interaction aggregate.

    Mutated only by ``SessionService``. ``version`` is a monotonic append/
    sequence counter bumped on every durable write (start/turn/message/outcome/
    completion), so a reader can detect how many authoritative appends have
    occurred. ``recovered_from_turn_index`` records bounded turn-lease recovery.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    session_id: str
    node_key: str
    execution_id: str
    assignment_id: str | None = Field(default=None, min_length=1)
    interaction_kind: DurableInteractionKind = "team"
    team_id: str | None = None
    protocol_mode: str | None = None
    topology: str | None = None
    member_ids: tuple[str, ...] = ()
    workspace_id: str | None = None
    status: InteractionStatus = InteractionStatus.PENDING
    turns: tuple[DurableTurn, ...] = ()
    messages: tuple[DurableMessage, ...] = ()
    outcome: DurableProtocolOutcome | None = None
    decisions: tuple[DurableCoordinationDecision, ...] = ()
    version: int = 0
    recovered_from_turn_index: int | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)

    def turn_by_index(self, turn_index: int) -> DurableTurn | None:
        for turn in self.turns:
            if turn.turn_index == turn_index:
                return turn
        return None

    def message_by_id(self, message_id: str) -> DurableMessage | None:
        for message in self.messages:
            if message.id == message_id:
                return message
        return None


def protocol_facts(interaction: DurableInteraction) -> ProtocolFacts:
    """The neutral facts view ``hydramind.mas.protocol_semantics`` reads (WP4a)."""

    return ProtocolFacts(
        turns=tuple(
            TurnFact(turn.turn_index, turn.agent_id, turn.status.value, turn.admitted_outcome_digest)
            for turn in interaction.turns
        ),
        messages=tuple(
            MessageFact(message.id, message.sender, message.turn_index, message.content)
            for message in interaction.messages
        ),
        decisions=tuple(
            DecisionFact(
                decision.producer_turn_index,
                decision.producer_agent_id,
                decision.kind,
                decision.target_agent_id,
                decision.context_refs,
                decision.decision_digest,
            )
            for decision in interaction.decisions
        ),
    )


def durable_interaction_payload(interaction: DurableInteraction) -> dict[str, Any]:
    """JSON payload for one durable interaction (for projections/tests)."""

    return interaction.model_dump(mode="json")


def canonical_child_request_digest(request_payload: dict[str, Any]) -> str:
    """Return the stable identity digest for one typed child delegation request."""

    canonical = json.dumps(
        request_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def coordination_decision_id(interaction_id: str, producer_turn_index: int) -> str:
    """Stable id of the decision produced by one orchestrator turn."""

    return f"decision-{interaction_id}-{producer_turn_index}"


def durable_message_id(interaction_id: str, turn_index: int, sender: str) -> str:
    """Stable id of the authoritative message one committed turn produced.

    Shared by Control (the writer) and the orchestration runtime (which resolves
    an assign's ``context_refs`` and a sub-agent's ``in_reply_to`` against it).
    """

    return f"msg-{interaction_id}-{turn_index}-{sender}"


def durable_interaction_id(session_id: str, node_key: str, assignment_id: str) -> str:
    """Address one admitted assignment independently of its execution attempts."""

    if not assignment_id:
        raise ValueError("interaction address requires an assignment binding")
    encoded = json.dumps([session_id, node_key, assignment_id], ensure_ascii=False,
                         separators=(",", ":"))
    return f"interaction-{hashlib.sha256(encoded.encode('utf-8')).hexdigest()}"


__all__ = [
    "COORDINATION_ASSIGNMENT_KEY",
    "COORDINATION_CONCLUDE_KEY",
    "CoordinationAssignment",
    "CoordinationConclusion",
    "CoordinationDecision",
    "CoordinationDecisionKind",
    "DurableCoordinationDecision",
    "DurableInteraction",
    "DurableInteractionKind",
    "DurableMessage",
    "DurableProtocolOutcome",
    "DurableTurn",
    "canonical_child_request_digest",
    "canonical_coordination_decision",
    "coordination_decision_digest",
    "coordination_decision_id",
    "durable_interaction_id",
    "durable_interaction_payload",
    "durable_message_id",
    "parse_coordination_decision",
    "protocol_facts",
]
