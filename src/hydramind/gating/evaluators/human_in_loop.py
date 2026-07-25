"""HumanInLoopEvaluator — explicit "halt for review" gate."""

from __future__ import annotations

from hydramind.control import (
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    GateVerdict,
    NodeState,
    RuntimeSession,
)
from hydramind.gating.base import GateContract


class HumanInLoopEvaluator:
    """Always returns REQUIRES_DECISION when the contract applies.

    Use this when an explicit human (or external system) decision is required
    before the node can advance. Pair with ``ControlPlane.apply_decision`` to
    consume the resulting decision.
    """

    def __init__(self, contract: GateContract) -> None:
        self.name = f"human_in_loop:{contract.ref}"
        self.contract = contract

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
            verdict=GateVerdict.REQUIRES_DECISION,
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
            reason_code="human_decision_required",
        )
