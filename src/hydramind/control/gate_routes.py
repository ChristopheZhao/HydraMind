"""Control's fixed route table from gate check facts (ADR-0015 D2).

Rows are evaluated top-down and the first match wins. The gate never names a
route; rows are added only by ADR. This is the single fact-to-route mapping.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from hydramind.control.gate_contracts import CheckCategory, CheckStatus, GateResult
from hydramind.control.states import SessionOrchestration


class GateRoute(StrEnum):
    LEGALITY_FAILED = "legality_failed"  # R1: node and session FAILED
    UNVERIFIABLE = "unverifiable"  # R2: suspended for a human; redo / fail only
    DELIVERY_FAILED_AUTONOMOUS = "delivery_failed_autonomous"  # R3: orchestrator
    DELIVERY_FAILED_DECLARED = "delivery_failed_declared"  # R4: suspended for a human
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
    return GateRoute.AUTHORIZED


class GateDecisionRefusedError(Exception):
    """A decision is not allowed on its stop's route row; nothing was written."""


def failed_delivery_checks(result: GateResult) -> tuple[str, ...]:
    return tuple(
        fact.evaluator_ref
        for fact in result.evaluator_results
        if fact.category is CheckCategory.DELIVERY and fact.status is CheckStatus.FAILED
    )


def decision_refusal(
    result: GateResult,
    orchestration: SessionOrchestration,
    *,
    accept: bool,
    accepted_checks: Sequence[str],
) -> str | None:
    """Why a decision is not allowed on this row, or None (ADR-0015 D2).

    Only a delivery failure (R3/R4) can be accepted, and an accept names exactly
    the failed delivery checks it accepts; R2 allows redo / fail only.
    """

    route = gate_route(result, orchestration)
    if route is GateRoute.LEGALITY_FAILED:
        return "a failed legality check admits no decision"
    if not accept:
        return "only an accept names accepted checks" if accepted_checks else None
    if route not in {
        GateRoute.DELIVERY_FAILED_AUTONOMOUS,
        GateRoute.DELIVERY_FAILED_DECLARED,
    }:
        return f"route {route.value} cannot be accepted; only redo or fail"
    failed = sorted(failed_delivery_checks(result))
    if len(set(accepted_checks)) != len(accepted_checks) or sorted(accepted_checks) != failed:
        return f"accept must name exactly the failed delivery checks {failed}"
    return None


__all__ = [
    "GateDecisionRefusedError",
    "GateRoute",
    "decision_refusal",
    "failed_delivery_checks",
    "gate_route",
]
