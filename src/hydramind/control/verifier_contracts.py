"""Control-owned task/quality contract provenance shared with verifiers and gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hydramind.control.gate_contracts import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    NodeGatePolicy,
    canonical_contract_digest,
)
from hydramind.control.models import AgentReport, RuntimeSession, TaskContract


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
SEMANTIC_PROFILE_REF = "hydramind.verifier.semantic-rubric"
SEMANTIC_PROFILE_VERSION = "1"
PROVENANCE_PROFILE_REF = "hydramind.verifier.contract-provenance"
PROVENANCE_PROFILE_VERSION = "1"

ARTIFACT_PROFILE_DIGEST = canonical_contract_digest(
    {"ref": ARTIFACT_PROFILE_REF, "version": ARTIFACT_PROFILE_VERSION}
)
CONTAINMENT_PROFILE_DIGEST = canonical_contract_digest(
    {"ref": CONTAINMENT_PROFILE_REF, "version": CONTAINMENT_PROFILE_VERSION}
)
SEMANTIC_PROFILE_DIGEST = canonical_contract_digest(
    {"ref": SEMANTIC_PROFILE_REF, "version": SEMANTIC_PROFILE_VERSION}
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
    if evaluator_ref == "artifact.semantic_rubric" or evaluator_ref.startswith(
        "artifact.semantic."
    ):
        return SEMANTIC_PROFILE_REF, SEMANTIC_PROFILE_VERSION, SEMANTIC_PROFILE_DIGEST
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
        rubric = quality.semantic_rubric
        if rubric is not None and rubric.enabled:
            required.update(f"artifact.semantic.{check.name}" for check in rubric.checks)
    return frozenset(required)


def implemented_verifier_refs(contract: TaskContract) -> frozenset[str]:
    """Proof contracts implemented today and activated by this task declaration."""
    if not contract.expected_artifacts:
        return frozenset()
    implemented = {"artifact.exists"}
    quality = contract.quality_contract
    if quality is not None:
        if quality.local_asset_refs_under_artifact_root:
            implemented.add("artifact.local_assets_contained")
        rubric = quality.semantic_rubric
        if rubric is not None and rubric.enabled:
            implemented.update(f"artifact.semantic.{check.name}" for check in rubric.checks)
    return frozenset(implemented)


def validate_task_proof_capability(contract: TaskContract) -> None:
    quality = contract.quality_contract
    rubric = quality.semantic_rubric if quality is not None else None
    if rubric is not None and rubric.enabled:
        names = [check.name for check in rubric.checks]
        if any(not name.strip() for name in names) or len(names) != len(set(names)):
            raise ValueError("unsupported semantic proof: check names must be nonblank and unique")
    missing = required_verifier_refs(contract) - implemented_verifier_refs(contract)
    if missing:
        raise ValueError(f"unsupported mandatory proof obligation(s); no active producer: {sorted(missing)}")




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
    "SEMANTIC_PROFILE_DIGEST",
    "SEMANTIC_PROFILE_REF",
    "SEMANTIC_PROFILE_VERSION",
    "VerificationContractProvenance",
    "contract_provenance",
    "evaluator_profile_digest",
    "expected_verifier_profile",
    "gate_policy_for_task_contract",
    "implemented_verifier_refs",
    "persisted_contract_provenance",
    "required_verifier_refs",
    "task_contract_has_verification_obligation",
    "validate_task_proof_capability",
]
