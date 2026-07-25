"""TimeoutEvaluator — flag attempts that have been RUNNING longer than allowed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hydramind.control import (
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    GateVerdict,
    NodeState,
    RuntimeSession,
)
from hydramind.control.states import AttemptStatus
from hydramind.gating.base import GateContract


class TimeoutEvaluator:
    """Return REQUIRES_DECISION when the latest RUNNING attempt has exceeded
    ``contract.timeout_seconds``.

    Returns ``None`` when:
    - ``contract.timeout_seconds`` is None
    - there is no attempt yet
    - the latest attempt has already finished
    - the elapsed time is within the budget
    """

    def __init__(self, contract: GateContract) -> None:
        if contract.timeout_seconds is None:
            raise ValueError(
                f"TimeoutEvaluator requires contract.timeout_seconds (got None) "
                f"for contract {contract.ref!r}"
            )
        self.name = f"timeout:{contract.ref}"
        self.contract = contract

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        del session
        assert self.contract.timeout_seconds is not None  # for type narrowing
        attempt = node.latest_attempt()
        if attempt is None or attempt.status is not AttemptStatus.RUNNING:
            return None
        budget = timedelta(seconds=self.contract.timeout_seconds)
        elapsed = datetime.now(UTC) - attempt.started_at
        timed_out = elapsed > budget
        feedback = (
            (
                FeedbackRecord(
                    source=self.name,
                    message="execution attempt exceeded the gate timeout",
                    target_node_key=node.key,
                    severity="warning",
                    evidence_refs=(outcome.trace_id,),
                ),
            )
            if timed_out
            else ()
        )
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            verdict=(
                GateVerdict.REQUIRES_DECISION if timed_out else GateVerdict.PASS
            ),
            evidence_refs=(outcome.trace_id,),
            feedback=feedback,
            reason_code="attempt_timed_out" if timed_out else "timeout_not_reached",
        )
