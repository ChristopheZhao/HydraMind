"""Typed projection of the Coordinator Agent's output (PLAN-20260809-001 WP2a).

Orchestration's ONLY job here is to parse what the coordinator already produced
into ``assign(target, instruction, expected_output?, context_refs?)`` or
``conclude(summary)``. It reads nothing else: no member order, no turn count,
no protocol, no history. Anything unparseable projects to ``None`` and Control
rejects the coordinator turn with zero writes (R-03) — there is no fallback
actor and no "closest" member.

The pure parser and the canonical digest live beside the durable fact they
produce (``hydramind.control.interaction_state``) so Control re-runs the SAME
function over the SAME committed content; this module is the Orchestration
seam over them. Canonical content shape (documented with the parser)::

    {"assignment": {"target": "<member id>", "instruction": "<text>",
                    "expected_output": "<text>"?, "context_refs": ["<msg id>", ...]?}}
    {"conclude": {"summary": "<text>"}}
"""

from __future__ import annotations

from collections.abc import Callable

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.interaction_state import (
    CoordinationAssignment,
    CoordinationConclusion,
    CoordinationDecision,
    coordination_decision_digest,
    parse_coordination_decision,
)
from hydramind.control.session_durable_interactions import child_result_content

DecisionProjection = Callable[[ExecutionEpisodeOutcome], CoordinationDecision | None]
"""What the loop hands ``invoke_child_episode`` for a coordinator turn."""


def project_coordination_decision(content: str) -> CoordinationDecision | None:
    """Parse committed coordinator content; ``None`` means no admissible decision."""

    return parse_coordination_decision(content)


def project_coordination_decision_from_outcome(
    outcome: ExecutionEpisodeOutcome,
) -> CoordinationDecision | None:
    """Project the SAME content Control will commit for this child outcome."""

    return project_coordination_decision(child_result_content(outcome))


def coordinator_conclusion_summary(content: str) -> str:
    """The summary of a committed ``conclude``; raises when the content is not one."""

    decision = project_coordination_decision(content)
    if not isinstance(decision, CoordinationConclusion):
        raise ValueError("coordinator content is not a conclude decision")
    return decision.summary


__all__ = [
    "CoordinationAssignment",
    "CoordinationConclusion",
    "CoordinationDecision",
    "DecisionProjection",
    "coordination_decision_digest",
    "coordinator_conclusion_summary",
    "project_coordination_decision",
    "project_coordination_decision_from_outcome",
]
