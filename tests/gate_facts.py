"""Deterministic test checks that report one fixed gate fact (ADR-0015 D1).

They replace the removed human-in-loop gate evaluator in tests: a stop for a human is
now a route-table row (R2 unverifiable, R4 declared delivery failure), not a
gate that "requires a decision".
"""

from __future__ import annotations

from hydramind.control import (
    CheckStatus,
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    NodeState,
    RuntimeSession,
)
from hydramind.gating import GateContract


class FixedFactEvaluator:
    """Always reports ``status`` for its contract when the contract applies."""

    def __init__(
        self,
        contract: GateContract,
        status: CheckStatus = CheckStatus.FAILED,
        *,
        reason_code: str = "review_check_failed",
    ) -> None:
        self.name = f"review_check:{contract.ref}"
        self.contract = contract
        self._status = status
        self._reason_code = reason_code

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=self.contract.category,
            status=self._status,
            feedback=(
                FeedbackRecord(
                    source=self.name,
                    message=self.contract.description or "review required",
                    target_node_key=node.key,
                    severity="warning",
                    evidence_refs=outcome.trace_event_refs,
                ),
            ),
            evidence_refs=outcome.trace_event_refs,
            reason_code=self._reason_code,
        )


__all__ = ["FixedFactEvaluator"]
