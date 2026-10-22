"""Control's fixed route table from gate check facts (ADR-0015 D2).

Rows are evaluated top-down and the first match wins. The gate never names a
route; rows are added only by ADR. This is the single fact-to-route mapping and
the single row x actor -> disposition table.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from hydramind.control.episode_contracts import ProposedTransitionKind
from hydramind.control.gate_contracts import (
    CheckCategory,
    CheckStatus,
    EpisodeGateSubject,
    GateResult,
)
from hydramind.control.states import DecisionActorKind, NodeResolution, SessionOrchestration


class GateRoute(StrEnum):
    LEGALITY_FAILED = "legality_failed"  # R1: node and session FAILED
    UNVERIFIABLE = "unverifiable"  # R2: suspended for a human; redo / fail only
    DELIVERY_FAILED_AUTONOMOUS = "delivery_failed_autonomous"  # R3: orchestrator
    DELIVERY_FAILED_DECLARED = "delivery_failed_declared"  # R4: suspended for a human
    EXECUTION_FAILED_AUTONOMOUS = "execution_failed_autonomous"  # R5a: orchestrator
    AUTHORIZED = "authorized"  # R5: execute the original proposal


def gate_route(result: GateResult, orchestration: SessionOrchestration) -> GateRoute:
    facts = result.evaluator_results
    if any(
        fact.category is CheckCategory.LEGALITY and fact.status is CheckStatus.FAILED
        for fact in facts
    ):
        return GateRoute.LEGALITY_FAILED
    if any(fact.status is CheckStatus.UNVERIFIABLE for fact in facts):
        return GateRoute.UNVERIFIABLE
    if any(fact.status is CheckStatus.FAILED for fact in facts):
        return (
            GateRoute.DELIVERY_FAILED_AUTONOMOUS
            if orchestration is SessionOrchestration.AUTONOMOUS
            else GateRoute.DELIVERY_FAILED_DECLARED
        )
    # R5a (ADR-0016): an authorized harness FAIL is the orchestrator's decision
    # point; in a declared session it executes (R5) by the recipe rule.
    if (
        orchestration is SessionOrchestration.AUTONOMOUS
        and isinstance(result.subject, EpisodeGateSubject)
        and result.subject.proposal.kind is ProposedTransitionKind.FAIL
    ):
        return GateRoute.EXECUTION_FAILED_AUTONOMOUS
    return GateRoute.AUTHORIZED


class DecisionRefusedError(Exception):
    """A submitted decision is inadmissible; nothing was written."""


_HUMAN = DecisionActorKind.HUMAN
_ORCHESTRATOR = DecisionActorKind.ORCHESTRATOR

# Row x actor -> allowed dispositions (ADR-0015 D2). A cell absent here admits
# no decision; R1 and R5 have no stop to decide. R5a admits no accept: there is
# no delivery to accept (ADR-0016).
ALLOWED_DISPOSITIONS: dict[tuple[GateRoute, DecisionActorKind], frozenset[NodeResolution]] = {
    (GateRoute.UNVERIFIABLE, _HUMAN): frozenset(
        {NodeResolution.REDO, NodeResolution.FAIL_SESSION}
    ),
    (GateRoute.DELIVERY_FAILED_AUTONOMOUS, _ORCHESTRATOR): frozenset(NodeResolution),
    (GateRoute.DELIVERY_FAILED_DECLARED, _HUMAN): frozenset(
        {NodeResolution.REDO, NodeResolution.ACCEPT, NodeResolution.FAIL_SESSION}
    ),
    (GateRoute.EXECUTION_FAILED_AUTONOMOUS, _ORCHESTRATOR): frozenset(
        {NodeResolution.REDO, NodeResolution.REPLACE, NodeResolution.FAIL_SESSION}
    ),
}


def failed_delivery_checks(result: GateResult) -> tuple[str, ...]:
    return tuple(
        fact.evaluator_ref
        for fact in result.evaluator_results
        if fact.category is CheckCategory.DELIVERY and fact.status is CheckStatus.FAILED
    )


def allowed_dispositions(
    route: GateRoute,
    actor_kind: DecisionActorKind,
) -> tuple[NodeResolution, ...]:
    allowed = ALLOWED_DISPOSITIONS.get((route, actor_kind), frozenset())
    return tuple(item for item in NodeResolution if item in allowed)


def decision_refusal(
    result: GateResult,
    route: GateRoute,
    *,
    actor_kind: DecisionActorKind,
    resolution: NodeResolution,
    accepted_checks: Sequence[str],
) -> str | None:
    """Why this actor's disposition is not allowed on the stop's row, or None.

    An accept names exactly the failed delivery checks it accepts (ADR-0015 D2).
    """

    allowed = allowed_dispositions(route, actor_kind)
    if resolution not in allowed:
        permitted = [item.value for item in allowed] or "no decision"
        return (
            f"route {route.value} allows {actor_kind.value} {permitted}; "
            f"not {resolution.value}"
        )
    if resolution is not NodeResolution.ACCEPT:
        return "only an accept names accepted checks" if accepted_checks else None
    failed = sorted(failed_delivery_checks(result))
    if len(set(accepted_checks)) != len(accepted_checks) or sorted(accepted_checks) != failed:
        return f"accept must name exactly the failed delivery checks {failed}"
    return None


__all__ = [
    "ALLOWED_DISPOSITIONS",
    "DecisionRefusedError",
    "GateRoute",
    "allowed_dispositions",
    "decision_refusal",
    "failed_delivery_checks",
    "gate_route",
]
