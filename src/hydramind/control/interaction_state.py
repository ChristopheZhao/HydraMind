"""Durable, control-owned native MAS interaction state.

This module introduces the AUTHORITATIVE durable form of native MAS interaction
state, distinct from the :class:`InteractionLogRecord` projection in
``models.py``:

- The kernel ``Interaction``/``Turn``/``Message`` value types
  (``hydramind.kernel.contracts``) stay orchestration-private and ephemeral —
  the runtime advances them in memory and they are lost on crash.
- ``InteractionLogRecord`` is an append-only PROJECTION carrying only a bounded
  ``content_preview`` (max 512 chars). It is NOT authoritative durable state.
- The aggregates here are the durable, control-owned source of truth: full
  authoritative message content, turn status, a version/append sequence, and a
  recovery marker. They are persisted on ``RuntimeSession`` and mutated ONLY by
  ``SessionService`` (single-writer rule, AGENTS.md §3).

Child execution claims, outcome evidence, GateResult, and authoritative
messages are stored on these aggregates. Scheduling and actor selection remain
outside Control.

Protocol outcomes reuse the S3b typed contracts
(``hydramind.mas.protocol_outcomes``) as the payload — the canonicalization /
tally logic is not duplicated here.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.gate_contracts import (
    BUILTIN_NO_GATE_POLICY,
    GateResult,
    NodeGatePolicy,
)
from hydramind.kernel.contracts import (
    InteractionStatus,
    MessageRole,
    TurnStatus,
)
from hydramind.mas.protocol_outcomes import CoordinatorOutcome, VoteOutcome


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
    """Typed durable wrapper for a vote/coordinator protocol outcome.

    Reuses the S3b typed outcomes as the payload (no duplicate canonicalization
    logic). Exactly one of ``vote``/``coordinator`` is set per interaction.
    """

    model_config = ConfigDict(frozen=True)

    vote: VoteOutcome | None = None
    coordinator: CoordinatorOutcome | None = None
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


def durable_interaction_id(session_id: str, node_key: str) -> str:
    """Stable durable-interaction id keyed by ``(session_id, node_key)``.

    The durable interaction belongs to the NODE, not to a single node attempt.
    Attempts of the same node (each with its own ``execution_id``) share/continue
    one durable interaction, so a fresh attempt after a crash/requeue can locate
    and resume the prior in-progress interaction instead of starting a new one.
    """

    return f"interaction-{session_id}-{node_key}"


__all__ = [
    "DurableInteraction",
    "DurableInteractionKind",
    "DurableMessage",
    "DurableProtocolOutcome",
    "DurableTurn",
    "canonical_child_request_digest",
    "durable_interaction_id",
    "durable_interaction_payload",
]
