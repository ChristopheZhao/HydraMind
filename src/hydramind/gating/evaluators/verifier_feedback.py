"""Gate evaluator that consumes admitted typed verifier evidence."""

from __future__ import annotations

from hydramind.control import (
    ExecutionEpisodeOutcome,
    GateEvaluatorResult,
    GateVerdict,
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
)
from hydramind.gating.base import GateContract, GateSeverity


class VerifierFeedbackEvaluator:
    """Authorize only complete, provenance-bearing verifier proof."""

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
            severity=GateSeverity.ADVISORY,
        )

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
            trace_id=outcome.trace_id,
        )

        statuses = {item.proof_status for item in evidence}
        if coverage_issue is not None:
            verdict = GateVerdict.NOT_PROVEN
            reason_code = coverage_issue
        elif VerifierProofStatus.FAILED in statuses:
            verdict = GateVerdict.REQUIRES_DECISION
            reason_code = "verifier_failed"
        elif statuses.intersection(
            {VerifierProofStatus.NOT_PROVEN, VerifierProofStatus.DEGRADED}
        ):
            verdict = GateVerdict.NOT_PROVEN
            reason_code = "verifier_not_proven"
        else:
            verdict = GateVerdict.PASS
            reason_code = "verifier_proof_complete"

        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            verdict=verdict,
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
    trace_id: str,
) -> str | None:
    if provenance is None:
        return "verifier_evidence_without_task_contract"
    if provenance.issue is not None or provenance.task_contract is None:
        return provenance.issue or "task_contract_not_proven"
    contract = provenance.task_contract
    required = set(contract.verifier_refs)
    if contract.expected_artifacts:
        required.add("artifact.exists")
    if contract.acceptance_criteria:
        required.add("task.acceptance_criteria")
    if contract.negative_cases:
        required.add("task.negative_cases")
    quality = contract.quality_contract
    if quality is not None:
        if quality.local_asset_refs_under_artifact_root:
            required.add("artifact.local_assets_contained")
        if quality.min_length > 0:
            required.add("quality.min_length")
        if quality.required_sections:
            required.add("quality.required_sections")
        if quality.min_reference_urls > 0:
            required.add("quality.reference_urls")
        if quality.min_image_refs > 0:
            required.add("quality.image_refs")
        if quality.min_local_image_refs > 0:
            required.add("quality.local_image_refs")
        rubric = quality.semantic_rubric
        if rubric is not None and rubric.enabled:
            required.update(f"artifact.semantic.{check.name}" for check in rubric.checks)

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
        if item.evaluator_ref.startswith("artifact.semantic."):
            if not item.semantic_invocations:
                return "semantic_invocation_provenance_missing"
            ordinals = [call.invocation_ordinal for call in item.semantic_invocations]
            if len(ordinals) != len(set(ordinals)):
                return "semantic_invocation_ordinal_conflict"
            if any(call.trace_id != trace_id for call in item.semantic_invocations):
                return "semantic_invocation_trace_mismatch"
        consistency_issue = _typed_evidence_issue(item, contract)
        if consistency_issue is not None:
            return consistency_issue
    return None


def _typed_evidence_issue(
    item: VerifierResult,
    contract: TaskContract,
) -> str | None:
    if item.evaluator_ref in {
        "artifact.semantic_rubric",
        "task_contract.provenance",
    }:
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
    elif item.evaluator_ref.startswith("artifact.semantic."):
        semantic = item.semantic_check
        if semantic is None:
            return "semantic_check_evidence_missing"
        check_name = item.evaluator_ref.removeprefix("artifact.semantic.")
        if semantic.check_ref != check_name:
            return "semantic_check_identity_mismatch"
        quality = contract.quality_contract
        rubric = quality.semantic_rubric if quality is not None else None
        check = next(
            (
                candidate
                for candidate in rubric.checks
                if candidate.name == check_name
            ),
            None,
        ) if rubric is not None else None
        if (
            check is None
            or semantic.criterion != check.description
            or semantic.min_score != check.min_score
        ):
            return "semantic_contract_mismatch"
        score_passes = item.score is not None and item.score >= semantic.min_score
        mismatch = (
            item.score is not None
            and semantic.judge_passed is not None
            and semantic.judge_passed != score_passes
        )
        expected_status = (
            VerifierProofStatus.NOT_PROVEN
            if item.score is None or semantic.judge_passed is None or mismatch
            else VerifierProofStatus.PROVEN
            if score_passes
            else VerifierProofStatus.FAILED
        )
        if semantic.score_judge_mismatch is not mismatch:
            return "semantic_mismatch_flag_conflict"
        if item.proof_status is not expected_status:
            return "semantic_status_conflict"
    return None


__all__ = ["VerifierFeedbackEvaluator"]
