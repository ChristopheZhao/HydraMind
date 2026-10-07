"""Control's fixed route table from gate check facts (ADR-0015 D2).

Rows are evaluated top-down and the first match wins. The gate never names a
route; rows are added only by ADR. This is the single fact-to-route mapping.
"""

from __future__ import annotations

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


__all__ = ["GateRoute", "gate_route"]
