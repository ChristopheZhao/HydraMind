"""SchemaCheckEvaluator — validate AgentReport.output against a Pydantic model."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from hydramind.control import (
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    GateVerdict,
    NodeState,
    RuntimeSession,
)
from hydramind.gating.base import GateContract

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass


class SchemaCheckEvaluator:
    """Validate an agent's report.output against a Pydantic model.

    PASS when validation succeeds.
    REQUIRES_DECISION when validation fails (so the caller decides whether to
    revise the node or accept anyway).
    """

    def __init__(self, contract: GateContract, schema: type[BaseModel]) -> None:
        self.name = f"schema_check:{contract.ref}"
        self.contract = contract
        self._schema = schema

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session, node
        try:
            self._schema.model_validate(outcome.report.output)
        except ValidationError:
            return GateEvaluatorResult(
                evaluator_ref=self.name,
                contract_ref=self.contract.ref,
                contract_version=self.contract.version,
                contract_digest=self.contract.digest,
                verdict=GateVerdict.REQUIRES_DECISION,
                feedback=(
                    FeedbackRecord(
                        source=self.name,
                        message=f"{self._schema.__name__} validation failed",
                        severity="error",
                    ),
                ),
                reason_code="schema_validation_failed",
            )
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            verdict=GateVerdict.PASS,
            reason_code="schema_validation_proven",
        )
