"""Typed coordination decision: the protocol parameter of autonomous orchestration.

The session orchestrator drives an autonomous team's trajectory with exactly
two decisions, parsed from its committed turn content (ADR-0013):

    {"assignment": {"target": "<member id>", "instruction": "<text>",
                    "expected_output": "<text>"?, "context_refs": ["<msg id>", ...]?}}
    {"conclude": {"summary": "<text>"}}

``target`` (a roster sub-agent id) and ``instruction`` are required non-empty
strings; ``expected_output`` is an optional string; ``context_refs`` is an
optional list of distinct non-empty message ids. Any other shape parses to
``None``: there is no default target, no fallback to member order and no
"closest" member.

Pure: Orchestration projects the decision before the commit and Control
re-runs the SAME parser over the SAME committed content; the canonical digest
binds the durable fact to that content (PLAN-20260809-001 WP2a / WP4a).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

CoordinationDecisionKind = Literal["assign", "conclude"]

COORDINATION_ASSIGNMENT_KEY = "assignment"
COORDINATION_CONCLUDE_KEY = "conclude"
_ASSIGNMENT_KEYS = frozenset({"target", "instruction", "expected_output", "context_refs"})
_CONCLUDE_KEYS = frozenset({"summary"})


@dataclass(frozen=True)
class CoordinationAssignment:
    """A parsed ``assign``: the orchestrator hands ONE sub-agent ONE instruction."""

    target: str
    instruction: str
    expected_output: str | None = None
    context_refs: tuple[str, ...] = ()

    @property
    def kind(self) -> CoordinationDecisionKind:
        return "assign"


@dataclass(frozen=True)
class CoordinationConclusion:
    """A parsed ``conclude``: the orchestrator ends the interaction."""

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
    """Parse the orchestrator's committed content into a typed decision, or ``None``.

    Pure: reads nothing but ``content``. ``None`` means "no admissible
    decision" and is rejected by Control with zero writes.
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


__all__ = [
    "COORDINATION_ASSIGNMENT_KEY",
    "COORDINATION_CONCLUDE_KEY",
    "CoordinationAssignment",
    "CoordinationConclusion",
    "CoordinationDecision",
    "CoordinationDecisionKind",
    "canonical_coordination_decision",
    "coordination_decision_digest",
    "parse_coordination_decision",
]
