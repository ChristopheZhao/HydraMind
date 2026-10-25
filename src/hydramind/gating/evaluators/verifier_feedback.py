"""Gate evaluator that consumes admitted typed verifier evidence."""

from __future__ import annotations

from hydramind.control import (
    CheckCategory,
    CheckStatus,
    ExecutionEpisodeOutcome,
    GateEvaluatorResult,
    NodeState,
    RuntimeSession,
    TaskContract,
)
from hydramind.control.episode_contracts import VerifierProofStatus, VerifierResult
from hydramind.control.gate_contracts import VERIFIER_FEEDBACK_CONTRACT
from hydramind.control.verifier_contracts import (
    VerificationContractProvenance,
    expected_verifier_profile,
    persisted_contract_provenance,
    required_verifier_refs,
    verifier_occurrence_issue,
)
from hydramind.gating.base import GateContract


class VerifierFeedbackEvaluator:
    """Report one delivery fact over complete, provenance-bearing verifier proof."""

    name = "verifier_feedback"

    def __init__(
        self,
        *,
        contract: GateContract | None = None,
    ) -> None:
        self.contract = contract or GateContract(
            ref=VERIFIER_FEEDBACK_CONTRACT[0],
            version=VERIFIER_FEEDBACK_CONTRACT[1],
            description="Halt when required verifier proof is not established.",
        )
        if self.contract.category is not CheckCategory.DELIVERY:
            raise ValueError("VerifierFeedbackEvaluator reports delivery facts only")

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        evidence = outcome.verifier_evidence
        if not evidence:
            return None

        provenance = persisted_contract_provenance(
            session=session,
            node_key=node.key,
        )
        coverage_issue = _coverage_issue(
            evidence=evidence,
            provenance=provenance,
        ) or verifier_occurrence_issue(session, node.key, outcome)

        # A failed deterministic check subsumes proof it made unavailable
        # (e.g. containment of a missing artifact), so FAILED precedes NOT_PROVEN.
        statuses = {item.proof_status for item in evidence}
        if coverage_issue is not None:
            status = CheckStatus.UNVERIFIABLE
            reason_code = coverage_issue
        elif VerifierProofStatus.FAILED in statuses:
            status = CheckStatus.FAILED
            reason_code = "verifier_failed"
        elif statuses.intersection(
            {VerifierProofStatus.NOT_PROVEN, VerifierProofStatus.DEGRADED}
        ):
            status = CheckStatus.UNVERIFIABLE
            reason_code = "verifier_not_proven"
        else:
            status = CheckStatus.PASSED
            reason_code = "verifier_proof_complete"

        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=CheckCategory.DELIVERY,
            status=status,
            consumed_verifier_result_ids=tuple(
                dict.fromkeys(item.result_id for item in evidence)
            ),
            evidence_refs=tuple(
                dict.fromkeys(
                    ref
                    for item in evidence
                    for ref in (*item.artifact_refs, *item.evidence_refs)
                )
            ),
            feedback=outcome.report.feedback,
            reason_code=reason_code,
        )


def _coverage_issue(
    *,
    evidence: tuple[VerifierResult, ...],
    provenance: VerificationContractProvenance | None,
) -> str | None:
    if provenance is None:
        return "verifier_evidence_without_task_contract"
    if provenance.issue is not None or provenance.task_contract is None:
        return provenance.issue or "task_contract_not_proven"
    contract = provenance.task_contract
    required = required_verifier_refs(contract)

    actual = [item.evaluator_ref for item in evidence]
    if len(actual) != len(set(actual)):
        return "duplicate_verifier_result"
    if set(actual) != required:
        return "verifier_coverage_mismatch"

    for item in evidence:
        expected_profile = expected_verifier_profile(item.evaluator_ref)
        if expected_profile is None or expected_profile != (
            item.evaluator_profile_ref,
            item.evaluator_profile_version,
            item.evaluator_profile_digest,
        ):
            return "verifier_profile_mismatch"
        if (
            item.task_contract_ref != provenance.task_contract_ref
            or item.task_contract_digest != provenance.task_contract_digest
            or item.quality_contract_ref != provenance.quality_contract_ref
            or item.quality_contract_digest != provenance.quality_contract_digest
        ):
            return "verifier_contract_provenance_mismatch"
        consistency_issue = _typed_evidence_issue(item, contract)
        if consistency_issue is not None:
            return consistency_issue
    return None


def _typed_evidence_issue(
    item: VerifierResult,
    contract: TaskContract,
) -> str | None:
    if item.evaluator_ref == "task_contract.provenance":
        if item.proof_status not in {
            VerifierProofStatus.NOT_PROVEN,
            VerifierProofStatus.DEGRADED,
        }:
            return "internal_summary_cannot_prove"
    elif item.evaluator_ref == "artifact.exists":
        facts = item.artifact_evidence
        if facts is None:
            return "artifact_evidence_missing"
        present = set(facts.present_refs)
        missing = set(facts.missing_refs)
        invalid = set(facts.invalid_refs)
        expected = set(contract.expected_artifacts)
        if (
            present.intersection(missing)
            or present.intersection(invalid)
            or missing.intersection(invalid)
            or present.union(missing, invalid) != expected
            or set(item.artifact_refs) != expected
            or set(item.evidence_refs) != present
        ):
            return "artifact_evidence_conflict"
        expected_status = (
            VerifierProofStatus.PROVEN
            if not missing and not invalid
            else VerifierProofStatus.FAILED
        )
        if item.proof_status is not expected_status:
            return "artifact_status_conflict"
    elif item.evaluator_ref == "artifact.local_assets_contained":
        facts = item.artifact_evidence
        if facts is None:
            return "containment_evidence_missing"
        present = set(facts.present_refs)
        missing = set(facts.missing_refs)
        invalid = set(facts.invalid_refs)
        if (
            present.intersection(missing)
            or present.intersection(invalid)
            or missing.intersection(invalid)
            or set(item.evidence_refs) != present
        ):
            return "containment_evidence_conflict"
        expected_status = (
            VerifierProofStatus.NOT_PROVEN
            if not facts.source_artifact_available
            else VerifierProofStatus.PROVEN
            if not missing and not invalid
            else VerifierProofStatus.FAILED
        )
        if item.proof_status is not expected_status:
            return "containment_status_conflict"
    return None


__all__ = ["VerifierFeedbackEvaluator"]
