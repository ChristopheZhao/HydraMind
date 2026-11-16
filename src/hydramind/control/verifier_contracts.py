"""Control-owned task/quality contract provenance shared with verifiers and gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.gate_contracts import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    GateResult,
    NodeGatePolicy,
    canonical_contract_digest,
)
from hydramind.control.models import AgentReport, RuntimeSession, TaskContract, WorkflowNodeSpec


@dataclass(frozen=True)
class VerificationContractProvenance:
    task_contract: TaskContract | None
    task_contract_ref: str
    task_contract_digest: str
    quality_contract_ref: str | None
    quality_contract_digest: str | None
    issue: str | None = None


ARTIFACT_PROFILE_REF = "hydramind.verifier.artifact-exists"
ARTIFACT_PROFILE_VERSION = "1"
CONTAINMENT_PROFILE_REF = "hydramind.verifier.artifact-containment"
CONTAINMENT_PROFILE_VERSION = "1"
PROVENANCE_PROFILE_REF = "hydramind.verifier.contract-provenance"
PROVENANCE_PROFILE_VERSION = "1"

ARTIFACT_PROFILE_DIGEST = canonical_contract_digest(
    {"ref": ARTIFACT_PROFILE_REF, "version": ARTIFACT_PROFILE_VERSION}
)
CONTAINMENT_PROFILE_DIGEST = canonical_contract_digest(
    {"ref": CONTAINMENT_PROFILE_REF, "version": CONTAINMENT_PROFILE_VERSION}
)
PROVENANCE_PROFILE_DIGEST = canonical_contract_digest(
    {"ref": PROVENANCE_PROFILE_REF, "version": PROVENANCE_PROFILE_VERSION}
)


def expected_verifier_profile(evaluator_ref: str) -> tuple[str, str, str] | None:
    if evaluator_ref == "artifact.exists":
        return ARTIFACT_PROFILE_REF, ARTIFACT_PROFILE_VERSION, ARTIFACT_PROFILE_DIGEST
    if evaluator_ref == "artifact.local_assets_contained":
        return (
            CONTAINMENT_PROFILE_REF,
            CONTAINMENT_PROFILE_VERSION,
            CONTAINMENT_PROFILE_DIGEST,
        )
    if evaluator_ref == "task_contract.provenance":
        return (
            PROVENANCE_PROFILE_REF,
            PROVENANCE_PROFILE_VERSION,
            PROVENANCE_PROFILE_DIGEST,
        )
    return None


def task_contract_has_verification_obligation(contract: TaskContract) -> bool:
    return bool(required_verifier_refs(contract))


def required_verifier_refs(contract: TaskContract) -> frozenset[str]:
    """Derive mandatory proof identities without deciding task quality."""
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
    return frozenset(required)


def verifier_occurrence_issue(
    session: RuntimeSession,
    node_key: str,
    outcome: ExecutionEpisodeOutcome,
) -> str | None:
    """Check producer occurrence without imposing a parent task on child turns."""

    evidence = outcome.verifier_evidence
    node = session.nodes.get(node_key)
    if node is not None and any(
        attempt.id == outcome.execution_id for attempt in node.attempts
    ):
        provenance = persisted_contract_provenance(session=session, node_key=node_key)
        if provenance is not None and provenance.task_contract is not None:
            required = required_verifier_refs(provenance.task_contract)
            supplied = {item.evaluator_ref for item in evidence}
            if required - supplied:
                return (
                    "verifier_occurrence_coverage_missing" if evidence
                    else "verifier_occurrence_evidence_missing"
                )
    expected = (session.id, node_key, outcome.execution_id, outcome.trace_id)
    for item in evidence:
        actual = (item.session_id, item.node_key, item.execution_id, item.trace_id)
        if not all(actual):
            return "verifier_occurrence_binding_missing"
        if actual != expected:
            return "verifier_occurrence_binding_mismatch"
    return None


def implemented_verifier_refs(contract: TaskContract) -> frozenset[str]:
    """Proof contracts implemented today and activated by this task declaration."""
    if not contract.expected_artifacts:
        return frozenset()
    implemented = {"artifact.exists"}
    quality = contract.quality_contract
    if quality is not None:
        if quality.local_asset_refs_under_artifact_root:
            implemented.add("artifact.local_assets_contained")
    return frozenset(implemented)


def gate_policy_for_task_contract(contract: TaskContract) -> NodeGatePolicy:
    """Derive the framework-owned goal-node policy before blueprint persistence."""

    return (
        BUILTIN_REQUIRED_GATE_POLICY
        if task_contract_has_verification_obligation(contract)
        else BUILTIN_NO_GATE_POLICY
    )


def contract_provenance(
    *,
    session: RuntimeSession,
    node_config: dict[str, Any],
    report: AgentReport,
) -> VerificationContractProvenance | None:
    """Resolve only the task contract persisted in Control's workflow snapshot."""

    authoritative = persisted_contract_provenance(
        session=session,
        node_key=report.node_key,
    )
    supplied_raw = node_config.get("task_contract")
    if authoritative is None:
        if supplied_raw is None:
            return None
        return _invalid_context(
            session=session,
            node_key=report.node_key,
            raw=supplied_raw,
            issue="task_contract_not_persisted",
        )

    authoritative_raw = session.workflow_blueprint.node_spec(
        report.node_key
    ).config.get("task_contract")
    if supplied_raw != authoritative_raw:
        return VerificationContractProvenance(
            task_contract=None,
            task_contract_ref=authoritative.task_contract_ref,
            task_contract_digest=authoritative.task_contract_digest,
            quality_contract_ref=None,
            quality_contract_digest=None,
            issue="task_contract_source_conflict",
        )
    return authoritative


def persisted_contract_provenance(
    *,
    session: RuntimeSession,
    node_key: str,
) -> VerificationContractProvenance | None:
    spec = session.workflow_blueprint.node_spec(node_key)
    authoritative_raw = spec.config.get("task_contract")
    if authoritative_raw is None:
        return None
    task_ref = _task_contract_ref(session, node_key)
    task_digest = canonical_contract_digest(authoritative_raw)
    if not isinstance(authoritative_raw, dict):
        return VerificationContractProvenance(
            task_contract=None,
            task_contract_ref=task_ref,
            task_contract_digest=task_digest,
            quality_contract_ref=None,
            quality_contract_digest=None,
            issue="task_contract_not_an_object",
        )
    try:
        contract = TaskContract.model_validate(authoritative_raw)
    except ValidationError:
        return VerificationContractProvenance(
            task_contract=None,
            task_contract_ref=task_ref,
            task_contract_digest=task_digest,
            quality_contract_ref=None,
            quality_contract_digest=None,
            issue="task_contract_invalid",
        )
    quality = contract.quality_contract
    quality_ref = f"{task_ref}/quality-contract" if quality is not None else None
    quality_digest = (
        canonical_contract_digest(quality.model_dump(mode="json"))
        if quality is not None
        else None
    )
    return VerificationContractProvenance(
        task_contract=contract,
        task_contract_ref=task_ref,
        task_contract_digest=canonical_contract_digest(
            contract.model_dump(mode="json")
        ),
        quality_contract_ref=quality_ref,
        quality_contract_digest=quality_digest,
    )


def evaluator_profile_digest(*, ref: str, version: str) -> str:
    return canonical_contract_digest({"ref": ref, "version": version})


def _invalid_context(
    *,
    session: RuntimeSession,
    node_key: str,
    raw: Any,
    issue: str,
) -> VerificationContractProvenance:
    return VerificationContractProvenance(
        task_contract=None,
        task_contract_ref=_task_contract_ref(session, node_key),
        task_contract_digest=canonical_contract_digest(raw),
        quality_contract_ref=None,
        quality_contract_digest=None,
        issue=issue,
    )


def _task_contract_ref(session: RuntimeSession, node_key: str) -> str:
    return (
        f"workflow://{session.workflow_name}@{session.workflow_version}"
        f"/nodes/{node_key}/task-contract"
    )


__all__ = [
    "ARTIFACT_PROFILE_DIGEST",
    "ARTIFACT_PROFILE_REF",
    "ARTIFACT_PROFILE_VERSION",
    "CONTAINMENT_PROFILE_DIGEST",
    "CONTAINMENT_PROFILE_REF",
    "CONTAINMENT_PROFILE_VERSION",
    "PROVENANCE_PROFILE_DIGEST",
    "PROVENANCE_PROFILE_REF",
    "PROVENANCE_PROFILE_VERSION",
    "VerificationContractProvenance",
    "contract_provenance",
    "evaluator_profile_digest",
    "expected_verifier_profile",
    "gate_policy_for_task_contract",
    "implemented_verifier_refs",
    "persisted_contract_provenance",
    "required_verifier_refs",
    "task_contract_has_verification_obligation",
    "verifier_occurrence_issue",
]


def validate_execution_proof_sources(
    spec: WorkflowNodeSpec, outcome: ExecutionEpisodeOutcome, gate: GateResult, *,
    allow_unverifiable: bool = False,
) -> None:
    """Verify original proof, retaining bound R2 diagnostics without granting delivery."""

    from hydramind.control.session_execution import ExecutionLeaseError

    raw = spec.config.get("task_contract")
    issues: list[str] = []
    try:
        contract = None if raw is None else TaskContract.model_validate(raw)
    except ValueError:
        contract = None
        issues.append("execution original task contract is invalid")
    supplied = {v.result_id: v for v in outcome.verifier_evidence}
    consumed = {v.result_id: v for v in gate.consumed_verifier_evidence}
    used = {ref for fact in gate.evaluator_results for ref in fact.consumed_verifier_result_ids}
    if set(consumed) != used or any(supplied.get(key) != value for key, value in consumed.items()):
        raise ExecutionLeaseError("Gate consumed proof differs from final execution proof")
    refs = {v.task_contract_ref for v in outcome.verifier_evidence}
    if len(refs) > 1:
        issues.append("execution proof task contract references disagree")
    for proof in outcome.verifier_evidence:
        if (proof.session_id != outcome.session_id or proof.node_key != outcome.node_key
                or proof.execution_id != outcome.execution_id or proof.trace_id != outcome.trace_id):
            issues.append("execution proof occurrence conflicts")
        profile = expected_verifier_profile(proof.evaluator_ref)
        if profile is not None and (proof.evaluator_profile_ref, proof.evaluator_profile_version,
                                    proof.evaluator_profile_digest) != profile:
            issues.append("execution verifier profile conflicts")
        if contract is None:
            issues.append("execution proof lacks an original task contract")
            continue
        if proof.task_contract_digest != canonical_contract_digest(contract.model_dump(mode="json")):
            issues.append("execution proof task contract digest conflicts")
        quality = contract.quality_contract
        quality_ref = None if quality is None else f"{proof.task_contract_ref}/quality-contract"
        quality_digest = None if quality is None else canonical_contract_digest(quality.model_dump(mode="json"))
        if proof.quality_contract_ref != quality_ref or proof.quality_contract_digest != quality_digest:
            issues.append("execution proof quality contract conflicts")
    if contract is not None:
        missing = required_verifier_refs(contract) - {v.evaluator_ref for v in outcome.verifier_evidence}
        if missing:
            issues.append("execution proof coverage is incomplete")
    source_reasons = {
        "verifier_evidence_without_task_contract", "task_contract_not_an_object", "task_contract_invalid",
        "task_contract_not_proven", "duplicate_verifier_result", "verifier_coverage_mismatch",
        "verifier_profile_mismatch", "verifier_contract_provenance_mismatch",
        "verifier_occurrence_binding_missing", "verifier_occurrence_binding_mismatch",
        "verifier_occurrence_coverage_missing", "verifier_occurrence_evidence_missing",
    }
    diagnostic_bound = any(
        fact.status.value == "unverifiable" and fact.category.value == "delivery"
        and fact.evaluator_ref in {"verifier_occurrence", "verifier_feedback"}
        and fact.contract_ref == f"hydramind.gate.{fact.evaluator_ref}"
        and fact.contract_version == "1" and fact.reason_code in source_reasons
        and set(fact.consumed_verifier_result_ids) == set(supplied)
        for fact in gate.evaluator_results
    )
    if issues and not (allow_unverifiable and diagnostic_bound):
        raise ExecutionLeaseError(issues[0])
