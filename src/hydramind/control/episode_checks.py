"""Mandatory deterministic episode checks, without routing or state mutation."""

from __future__ import annotations

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.gate_contracts import (
    CheckCategory,
    CheckStatus,
    GateEvaluatorResult,
    canonical_contract_digest,
)
from hydramind.control.models import RuntimeSession, WorkflowNodeSpec
from hydramind.control.verifier_contracts import verifier_occurrence_issue


def node_spec_digest(spec: WorkflowNodeSpec) -> str:
    return canonical_contract_digest(spec.model_dump(mode="json"))


def _fact(
    name: str, reason: str, *, status: CheckStatus = CheckStatus.FAILED,
    category: CheckCategory = CheckCategory.LEGALITY,
    evidence_refs: tuple[str, ...] = (), proof_ids: tuple[str, ...] = (),
) -> GateEvaluatorResult:
    ref = f"hydramind.gate.{name.split(':', 1)[0]}"
    return GateEvaluatorResult(
        evaluator_ref=name, contract_ref=ref, contract_version="1",
        contract_digest=canonical_contract_digest({"ref": ref, "version": "1"}),
        category=category, status=status, reason_code=reason,
        evidence_refs=evidence_refs, consumed_verifier_result_ids=proof_ids,
    )


def mandatory_episode_checks(
    session: RuntimeSession, node_key: str, outcome: ExecutionEpisodeOutcome,
) -> tuple[GateEvaluatorResult, ...]:
    facts: list[GateEvaluatorResult] = []
    if outcome.tool_permission_violations:
        facts.append(_fact("tool_permissions", "tool_call_not_permitted",
                           evidence_refs=(outcome.trace_id,)))
    issue = verifier_occurrence_issue(session, node_key, outcome)
    if issue is not None:
        facts.append(_fact(
            "verifier_occurrence", issue, status=CheckStatus.UNVERIFIABLE,
            category=CheckCategory.DELIVERY, evidence_refs=(outcome.trace_id,),
            proof_ids=tuple(item.result_id for item in outcome.verifier_evidence),
        ))
    return tuple(facts)
