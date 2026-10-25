"""Deterministic verifier runners for task contracts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from hydramind.control.episode_contracts import (
    AgentReport,
    FeedbackRecord,
    VerifierProofStatus,
    VerifierResult,
)
from hydramind.control.models import RuntimeSession, TaskContract, WorkflowBlueprint
from hydramind.control.verifier_contracts import (
    PROVENANCE_PROFILE_DIGEST as _PROVENANCE_PROFILE_DIGEST,
)
from hydramind.control.verifier_contracts import (
    PROVENANCE_PROFILE_REF as _PROVENANCE_PROFILE_REF,
)
from hydramind.control.verifier_contracts import (
    PROVENANCE_PROFILE_VERSION as _PROVENANCE_PROFILE_VERSION,
)
from hydramind.control.verifier_contracts import (
    VerificationContractProvenance,
    contract_provenance,
    implemented_verifier_refs,
    required_verifier_refs,
)
from hydramind.control.workflow_contract import (
    WorkflowAdmissionError,
    validate_workflow_blueprint,
)
from hydramind.orchestration.verification_content import (
    IMAGE_REF_RE as _IMAGE_REF_RE,
)
from hydramind.orchestration.verification_content import (
    artifact_feedback as _artifact_feedback,
)
from hydramind.orchestration.verification_content import (
    check_local_assets as _check_local_assets,
)
from hydramind.orchestration.verification_content import (
    extract_image_targets as _extract_image_targets,
)
from hydramind.orchestration.verification_content import (
    locate_existing_artifact as _locate_existing_artifact,
)
from hydramind.orchestration.verification_content import (
    verify_expected_artifacts as _verify_expected_artifacts,
)


class VerifierRunner(Protocol):
    """Produces typed verifier evidence for an agent report."""

    def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
        """Declare only proof produced for this contract, without executing it."""
        ...

    async def verify(
        self,
        *,
        session: RuntimeSession,
        node_config: dict[str, Any],
        report: AgentReport,
    ) -> AgentReport: ...


@dataclass(frozen=True)
class TaskContractVerifierRunner:
    """Run deterministic checks declared by ``TaskContract``."""

    artifact_root: Path

    def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
        return ("artifact.exists",) if contract.expected_artifacts else ()

    async def verify(
        self,
        *,
        session: RuntimeSession,
        node_config: dict[str, Any],
        report: AgentReport,
    ) -> AgentReport:
        provenance = contract_provenance(
            session=session,
            node_config=node_config,
            report=report,
        )
        if provenance is None:
            return report
        if provenance.issue is not None or provenance.task_contract is None:
            return _append_provenance_failure(report, provenance, session_id=session.id)
        contract = provenance.task_contract
        results: list[VerifierResult] = []
        feedback: list[FeedbackRecord] = []
        if contract.expected_artifacts:
            result = _verify_expected_artifacts(
                self.artifact_root,
                contract,
                provenance,
                session_id=session.id,
                node_key=report.node_key,
                execution_id=report.execution_id,
                trace_id=report.trace_id,
            )
            results.append(result)
            if result.proof_status is not VerifierProofStatus.PROVEN:
                feedback.append(_artifact_feedback(report.node_key, result))
        if not results and not feedback:
            return report
        return report.model_copy(
            update={
                "verifier_results": (*report.verifier_results, *results),
                "feedback": (*report.feedback, *feedback),
            }
        )


@dataclass(frozen=True)
class ArtifactContainmentVerifierRunner:
    """Boundary safety verifier: reject local image-asset paths that escape
    ``artifact_root`` (ADR-0008 artifact-root containment).

    This is the surviving safety carve-out of the deleted (S97) rule-based
    content-quality verifier. It runs ONLY the deterministic
    containment check — it does NOT enforce any quality threshold (length,
    sections, reference-url/image counts). It scans the produced artifact for
    local (non-URL) markdown image references and emits a typed
    ``artifact.local_assets_contained`` result that fails when any referenced
    local asset path resolves outside ``artifact_root`` (invalid) or is
    missing. ``GoalArtifactQualityContract.local_asset_refs_under_artifact_root``
    gates whether the containment check applies.
    """

    artifact_root: Path

    def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
        ref = "artifact.local_assets_contained"
        return (ref,) if ref in implemented_verifier_refs(contract) else ()

    async def verify(
        self,
        *,
        session: RuntimeSession,
        node_config: dict[str, Any],
        report: AgentReport,
    ) -> AgentReport:
        provenance = contract_provenance(
            session=session,
            node_config=node_config,
            report=report,
        )
        if provenance is None:
            return report
        if provenance.issue is not None or provenance.task_contract is None:
            return _append_provenance_failure(report, provenance, session_id=session.id)
        contract = provenance.task_contract
        if contract.quality_contract is None:
            return report
        quality = contract.quality_contract
        if not quality.local_asset_refs_under_artifact_root:
            return report
        artifact_ref, artifact_path = _locate_existing_artifact(
            self.artifact_root, contract.expected_artifacts
        )
        if artifact_path is None:
            image_targets: list[str] = []
        else:
            text = artifact_path.read_text(encoding="utf-8", errors="replace")
            image_targets = (
                _extract_image_targets(text) if _IMAGE_REF_RE.search(text) else []
            )
        new_feedback: list[FeedbackRecord] = []
        result = _check_local_assets(
            image_targets,
            self.artifact_root,
            artifact_ref,
            new_feedback,
            report.node_key,
            provenance,
            source_artifact_available=artifact_path is not None,
            session_id=session.id,
            execution_id=report.execution_id,
            trace_id=report.trace_id,
        )
        return report.model_copy(
            update={
                "verifier_results": (*report.verifier_results, result),
                "feedback": (*report.feedback, *new_feedback),
            }
        )


# Composite runs each runner in declared order, threading the evolving report.
@dataclass(frozen=True)
class CompositeVerifierRunner:
    """Run verifier runners in declared order, threading the report through each."""

    runners: tuple[VerifierRunner, ...]

    def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
        return tuple(ref for runner in self.runners for ref in runner.proof_refs(contract))

    async def verify(
        self,
        *,
        session: RuntimeSession,
        node_config: dict[str, Any],
        report: AgentReport,
    ) -> AgentReport:
        current = report
        for runner in self.runners:
            current = await runner.verify(
                session=session, node_config=node_config, report=current
            )
        return current


def validate_workflow_proof_producers(
    workflow: WorkflowBlueprint,
    runner: VerifierRunner | None,
) -> None:
    """Reject absent/incompatible configured proof before any task effect."""
    validate_workflow_blueprint(workflow)
    for node in workflow.nodes:
        raw = node.config.get("task_contract")
        if raw is None:
            continue
        contract = TaskContract.model_validate_json(json.dumps(raw), strict=True)
        required = required_verifier_refs(contract)
        if not required:
            continue
        actual = () if runner is None else runner.proof_refs(contract)
        if len(actual) != len(set(actual)) or set(actual) != required:
            raise WorkflowAdmissionError(
                f"node {node.key!r} has no exact configured proof producer coverage: "
                f"required={sorted(required)}, actual={sorted(actual)}"
            )


def _append_provenance_failure(
    report: AgentReport,
    provenance: VerificationContractProvenance,
    *,
    session_id: str,
) -> AgentReport:
    if any(
        item.evaluator_ref == "task_contract.provenance"
        for item in report.verifier_results
    ):
        return report
    result = VerifierResult(
        session_id=session_id,
        node_key=report.node_key,
        execution_id=report.execution_id,
        trace_id=report.trace_id,
        evaluator_ref="task_contract.provenance",
        evaluator_profile_ref=_PROVENANCE_PROFILE_REF,
        evaluator_profile_version=_PROVENANCE_PROFILE_VERSION,
        evaluator_profile_digest=_PROVENANCE_PROFILE_DIGEST,
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=VerifierProofStatus.NOT_PROVEN,
    )
    feedback = FeedbackRecord(
        source="verifier.contract_provenance",
        message=provenance.issue or "task contract provenance not proven",
        target_node_key=report.node_key,
        severity="error",
    )
    return report.model_copy(
        update={
            "verifier_results": (*report.verifier_results, result),
            "feedback": (*report.feedback, feedback),
        }
    )
