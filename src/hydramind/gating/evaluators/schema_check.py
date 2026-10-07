"""SchemaCheckEvaluator — validate AgentReport.output against a Pydantic model."""

from __future__ import annotations

from pydantic import BaseModel, ValidationError

from hydramind.control import (
    CheckCategory,
    CheckStatus,
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    NodeState,
    RuntimeSession,
)
from hydramind.gating.base import GateContract


class SchemaCheckEvaluator:
    """Report one delivery fact: report.output does or does not match a schema."""

    def __init__(self, contract: GateContract, schema: type[BaseModel]) -> None:
        if contract.category is not CheckCategory.DELIVERY:
            raise ValueError("SchemaCheckEvaluator reports delivery facts only")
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
                category=CheckCategory.DELIVERY,
                status=CheckStatus.FAILED,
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
            category=CheckCategory.DELIVERY,
            status=CheckStatus.PASSED,
            reason_code="schema_validation_proven",
        )
