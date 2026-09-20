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

PLAN-20260809-001 WP2a adds the single coordination fact of the centralized
adaptive team (``TEAM/COORDINATOR``; ``DELEGATION`` left the executed envelope
in WP2b): ``DurableCoordinationDecision``, appended to
``DurableInteraction.decisions`` by Control in the SAME atomic commit as the
coordinator turn that produced it. The fact is parsed from the coordinator's
committed message content with ``parse_coordination_decision`` (the canonical
shape is documented there) and bound to its producer through
``producer_outcome_digest`` and ``decision_digest``. Consumption of an
``assign`` is never stored: it is derived from the target's COMPLETED turn at
``producer_turn_index + 1``. The worker's return edge (WP2b) is likewise
derived, not stored as a new field: its ``DurableMessage.in_reply_to`` is the
id of the coordinator message that carried the consumed ``assign``
(``durable_message_id``).

Protocol outcomes reuse the S3b typed contracts
(``hydramind.mas.protocol_outcomes``) as the payload — the canonicalization /
tally logic is not duplicated here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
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


CoordinationDecisionKind = Literal["assign", "conclude"]


class DurableCoordinationDecision(BaseModel):
    """The single durable coordination fact of a centralized adaptive team.

    Written ONLY by Control, in the same atomic commit as the coordinator turn
    ``producer_turn_index`` whose committed message content it was parsed from.
    ``producer_outcome_digest`` equals that turn's ``admitted_outcome_digest``;
    ``decision_digest`` is :func:`coordination_decision_digest` of the parsed
    decision, so a stored fact that no longer matches its producer's committed
    content is rejected (PLAN-20260809-001 WP0R R-08). ``target_agent_id`` is a
    declared non-coordinator member for ``assign`` and ``None`` for ``conclude``.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    interaction_id: str
    producer_turn_index: int = Field(ge=0)
    producer_agent_id: str
    producer_outcome_digest: str
    kind: CoordinationDecisionKind
    target_agent_id: str | None = None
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

    def latest_decision(self) -> DurableCoordinationDecision | None:
        """The coordination fact that governs the next admission, if any."""

        return self.decisions[-1] if self.decisions else None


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
    """Stable id of the decision produced by one coordinator turn."""

    return f"decision-{interaction_id}-{producer_turn_index}"


def durable_message_id(interaction_id: str, turn_index: int, sender: str) -> str:
    """Stable id of the authoritative message one committed turn produced.

    Shared by Control (the writer) and the orchestration runtime (which resolves
    a coordinator's ``context_refs`` and a worker's ``in_reply_to`` against it).
    """

    return f"msg-{interaction_id}-{turn_index}-{sender}"


# --- typed coordination decision (pure parse / canonical digest) ---------------
#
# Canonical shape of the coordinator's committed content (the compact JSON that
# ``default_report_builder`` yields for a JSON object output, re-serialised by
# ``child_result_content`` with sorted keys). Exactly ONE top-level key:
#
#   {"assignment": {"target": "<member id>", "instruction": "<text>",
#                   "expected_output": "<text>"?, "context_refs": ["<msg id>", ...]?}}
#   {"conclude": {"summary": "<text>"}}
#
# ``target`` and ``instruction`` are required non-empty strings;
# ``expected_output`` is an optional string; ``context_refs`` is an optional list
# of distinct non-empty message ids. Any other shape parses to ``None``: there is
# no default target, no fallback to member order and no "closest" member.

COORDINATION_ASSIGNMENT_KEY = "assignment"
COORDINATION_CONCLUDE_KEY = "conclude"
_ASSIGNMENT_KEYS = frozenset({"target", "instruction", "expected_output", "context_refs"})
_CONCLUDE_KEYS = frozenset({"summary"})


@dataclass(frozen=True)
class CoordinationAssignment:
    """A parsed ``assign``: the coordinator hands ONE worker ONE instruction."""

    target: str
    instruction: str
    expected_output: str | None = None
    context_refs: tuple[str, ...] = ()

    @property
    def kind(self) -> CoordinationDecisionKind:
        return "assign"


@dataclass(frozen=True)
class CoordinationConclusion:
    """A parsed ``conclude``: the coordinator ends the interaction."""

    summary: str

    @property
    def kind(self) -> CoordinationDecisionKind:
        return "conclude"


CoordinationDecision = CoordinationAssignment | CoordinationConclusion


def _non_empty_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def parse_coordination_decision(content: str) -> CoordinationDecision | None:
    """Parse committed coordinator content into a typed decision, or ``None``.

    Pure: reads nothing but ``content``. A result of ``None`` means "no
    admissible decision" and is rejected by Control with zero writes.
    """

    text = content.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or len(payload) != 1:
        return None
    key, body = next(iter(payload.items()))
    if not isinstance(body, dict):
        return None
    if key == COORDINATION_CONCLUDE_KEY:
        if set(body) != _CONCLUDE_KEYS or not isinstance(body["summary"], str):
            return None
        return CoordinationConclusion(summary=body["summary"])
    if key != COORDINATION_ASSIGNMENT_KEY or not set(body) <= _ASSIGNMENT_KEYS:
        return None
    target = _non_empty_text(body.get("target"))
    instruction = _non_empty_text(body.get("instruction"))
    if target is None or instruction is None:
        return None
    expected_output: str | None = None
    if "expected_output" in body:
        expected_output = _non_empty_text(body["expected_output"])
        if expected_output is None:
            return None
    refs: tuple[str, ...] = ()
    if "context_refs" in body:
        raw_refs = body["context_refs"]
        if not isinstance(raw_refs, list):
            return None
        collected: list[str] = []
        for item in raw_refs:
            ref = _non_empty_text(item)
            if ref is None or ref in collected:
                return None
            collected.append(ref)
        refs = tuple(collected)
    return CoordinationAssignment(
        target=target,
        instruction=instruction,
        expected_output=expected_output,
        context_refs=refs,
    )


def canonical_coordination_decision(decision: CoordinationDecision) -> dict[str, Any]:
    """The canonical JSON-ready form the digest is computed over."""

    if isinstance(decision, CoordinationAssignment):
        return {
            "kind": "assign",
            "target": decision.target,
            "instruction": decision.instruction,
            "expected_output": decision.expected_output,
            "context_refs": list(decision.context_refs),
        }
    return {"kind": "conclude", "summary": decision.summary}


def coordination_decision_digest(decision: CoordinationDecision) -> str:
    """sha256 over the canonical parsed decision; shared by Orchestration and Control."""

    canonical = json.dumps(
        canonical_coordination_decision(decision),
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
]
