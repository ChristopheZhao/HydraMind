"""Deterministic artifact and content verification helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hydramind.control import (
    ArtifactVerificationEvidence,
    FeedbackRecord,
    TaskContract,
    VerifierProofStatus,
    VerifierResult,
)
from hydramind.control.verifier_contracts import (
    ARTIFACT_PROFILE_DIGEST,
    ARTIFACT_PROFILE_REF,
    ARTIFACT_PROFILE_VERSION,
    CONTAINMENT_PROFILE_DIGEST,
    CONTAINMENT_PROFILE_REF,
    CONTAINMENT_PROFILE_VERSION,
    VerificationContractProvenance,
)

URL_RE = re.compile(r"https?://[^\s)\]<>\"']+")
IMAGE_REF_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")


def verify_expected_artifacts(
    artifact_root: Path,
    contract: TaskContract,
    provenance: VerificationContractProvenance,
    *,
    session_id: str | None = None,
    node_key: str | None = None,
    execution_id: str | None = None,
    trace_id: str | None = None,
) -> VerifierResult:
    present: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    for raw_path in contract.expected_artifacts:
        resolved = artifact_path(artifact_root, raw_path)
        if resolved is None:
            invalid.append(raw_path)
        elif resolved.exists():
            present.append(raw_path)
        else:
            missing.append(raw_path)
    return VerifierResult(
        session_id=session_id,
        node_key=node_key,
        execution_id=execution_id,
        trace_id=trace_id,
        evaluator_ref="artifact.exists",
        evaluator_profile_ref=ARTIFACT_PROFILE_REF,
        evaluator_profile_version=ARTIFACT_PROFILE_VERSION,
        evaluator_profile_digest=ARTIFACT_PROFILE_DIGEST,
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=(
            VerifierProofStatus.PROVEN
            if not missing and not invalid
            else VerifierProofStatus.FAILED
        ),
        artifact_refs=contract.expected_artifacts,
        evidence_refs=tuple(present),
        artifact_evidence=ArtifactVerificationEvidence(
            present_refs=tuple(present),
            missing_refs=tuple(missing),
            invalid_refs=tuple(invalid),
        ),
    )


def artifact_path(artifact_root: Path, raw_path: str) -> Path | None:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return None
    root = artifact_root.resolve(strict=False)
    resolved = (root / candidate).resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        return None
    return resolved


def markdown_directory(artifact_root: Path, artifact_ref: str | None) -> Path:
    if not artifact_ref:
        return artifact_root.resolve(strict=False)
    candidate = Path(artifact_ref)
    if candidate.is_absolute():
        return artifact_root.resolve(strict=False)
    root = artifact_root.resolve(strict=False)
    resolved = (root / candidate).resolve(strict=False)
    return resolved.parent if resolved.suffix else resolved


def markdown_relative_artifact_path(
    artifact_root: Path,
    markdown_dir: Path,
    raw_path: str,
) -> Path | None:
    """Resolve a markdown-file-relative asset path under ``artifact_root``."""

    candidate = Path(raw_path)
    if candidate.is_absolute():
        return None
    root = artifact_root.resolve(strict=False)
    resolved = (markdown_dir / candidate).resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        return None
    return resolved


def artifact_feedback(node_key: str, result: VerifierResult) -> FeedbackRecord:
    artifact_evidence = result.artifact_evidence or ArtifactVerificationEvidence()
    missing_items = list(artifact_evidence.missing_refs)
    invalid_items = list(artifact_evidence.invalid_refs)
    return FeedbackRecord(
        source="verifier.artifact_exists",
        message=feedback_message(missing_items, invalid_items),
        target_node_key=node_key,
        severity="error",
        evidence_refs=tuple(str(item) for item in missing_items + invalid_items),
    )


def feedback_message(missing: list[Any], invalid: list[Any]) -> str:
    parts: list[str] = []
    if missing:
        parts.append(f"missing expected artifact(s): {', '.join(map(str, missing))}")
    if invalid:
        parts.append(f"invalid expected artifact path(s): {', '.join(map(str, invalid))}")
    return "; ".join(parts) or "expected artifact verification failed"


def locate_existing_artifact(
    artifact_root: Path,
    expected_artifacts: tuple[str, ...],
) -> tuple[str | None, Path | None]:
    for raw in expected_artifacts:
        resolved = artifact_path(artifact_root, raw)
        if resolved is None:
            continue
        if resolved.exists():
            return raw, resolved
    return None, None


def content_feedback(
    *,
    node_key: str,
    name: str,
    message: str,
) -> FeedbackRecord:
    return FeedbackRecord(
        source="verifier.content_quality",
        message=f"{name}: {message}",
        target_node_key=node_key,
        severity="error",
    )


def extract_image_targets(text: str) -> list[str]:
    return [match.group(1).strip() for match in IMAGE_REF_RE.finditer(text)]


def check_local_assets(
    image_targets: list[str],
    artifact_root: Path,
    artifact_ref: str | None,
    feedback: list[FeedbackRecord],
    node_key: str,
    provenance: VerificationContractProvenance,
    *,
    source_artifact_available: bool = True,
    session_id: str | None = None,
    execution_id: str | None = None,
    trace_id: str | None = None,
) -> VerifierResult:
    present: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    markdown_dir = markdown_directory(artifact_root, artifact_ref)
    for target in image_targets:
        if URL_RE.match(target):
            continue
        resolved = markdown_relative_artifact_path(
            artifact_root, markdown_dir, target
        )
        if resolved is None:
            invalid.append(target)
        elif resolved.exists():
            present.append(target)
        else:
            missing.append(target)
    result = VerifierResult(
        session_id=session_id,
        node_key=node_key,
        execution_id=execution_id,
        trace_id=trace_id,
        evaluator_ref="artifact.local_assets_contained",
        evaluator_profile_ref=CONTAINMENT_PROFILE_REF,
        evaluator_profile_version=CONTAINMENT_PROFILE_VERSION,
        evaluator_profile_digest=CONTAINMENT_PROFILE_DIGEST,
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=(
            VerifierProofStatus.NOT_PROVEN
            if not source_artifact_available
            else
            VerifierProofStatus.PROVEN
            if not missing and not invalid
            else VerifierProofStatus.FAILED
        ),
        artifact_refs=(artifact_ref,) if artifact_ref else (),
        evidence_refs=tuple(present),
        artifact_evidence=ArtifactVerificationEvidence(
            source_artifact_available=source_artifact_available,
            present_refs=tuple(present),
            missing_refs=tuple(missing),
            invalid_refs=tuple(invalid),
        ),
    )
    if result.proof_status is VerifierProofStatus.FAILED:
        parts: list[str] = []
        if missing:
            parts.append(f"missing local asset(s): {', '.join(missing)}")
        if invalid:
            parts.append(f"invalid local asset path(s): {', '.join(invalid)}")
        feedback.append(
            content_feedback(
                node_key=node_key,
                name="artifact.local_assets_contained",
                message="; ".join(parts) or "local asset verification failed",
            )
        )
    return result
