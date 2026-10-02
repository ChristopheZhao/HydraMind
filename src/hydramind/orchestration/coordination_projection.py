"""Orchestration seam over the typed coordination decision (PLAN-20260809-001 WP2a/WP4a).

Orchestration's ONLY job here is to hand ``invoke_child_episode`` the decision
projected from the SAME content Control will commit for an orchestrator turn. The
parser and the canonical digest live in ``hydramind.mas.coordination_decision``
so Control re-runs the SAME function over the SAME committed content; nothing
else is read here — no member order, no turn count, no protocol, no history.
Unparseable content projects to ``None`` and Control rejects the orchestrator
turn with zero writes (R-03): there is no fallback actor and no "closest" member.
"""

from __future__ import annotations

from collections.abc import Callable

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.session_durable_interactions import child_result_content
from hydramind.mas.coordination_decision import (
    CoordinationDecision,
    parse_coordination_decision,
)

DecisionProjection = Callable[[ExecutionEpisodeOutcome], CoordinationDecision | None]
"""What the loop hands ``invoke_child_episode`` for an orchestrator turn."""


def project_coordination_decision_from_outcome(
    outcome: ExecutionEpisodeOutcome,
) -> CoordinationDecision | None:
    """Project the SAME content Control will commit for this child outcome."""

    return parse_coordination_decision(child_result_content(outcome))


__all__ = ["DecisionProjection", "project_coordination_decision_from_outcome"]
