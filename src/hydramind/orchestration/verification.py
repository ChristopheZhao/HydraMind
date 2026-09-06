"""Deterministic verifier runners for task contracts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from hydramind.control.episode_contracts import (
    AgentReport,
    FeedbackRecord,
    SemanticInvocationEvidence,
    SemanticInvocationPhase,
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
    SEMANTIC_PROFILE_DIGEST as _SEMANTIC_PROFILE_DIGEST,
)
from hydramind.control.verifier_contracts import (
    SEMANTIC_PROFILE_REF as _SEMANTIC_PROFILE_REF,
)
from hydramind.control.verifier_contracts import (
    SEMANTIC_PROFILE_VERSION as _SEMANTIC_PROFILE_VERSION,
)
from hydramind.control.verifier_contracts import (
    VerificationContractProvenance,
    contract_provenance,
    implemented_verifier_refs,
    required_verifier_refs,
)
from hydramind.control.workflow_contract import validate_workflow_blueprint
from hydramind.harness import (
    InvocationResult,
    Message,
    MessageRole,
    ModelHint,
    ModelProvider,
)
from hydramind.orchestration.builtin_prompts import (
    SEMANTIC_VERIFIER_JSON_REPAIR_SYSTEM,
    SEMANTIC_VERIFIER_SYSTEM,
    render_semantic_verifier_json_repair_prompt,
    render_semantic_verifier_prompt,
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
from hydramind.orchestration.verification_semantic import (
    has_failed_deterministic_content_check as _has_failed_deterministic_content_check,
)
from hydramind.orchestration.verification_semantic import (
    semantic_degraded_report as _semantic_degraded_report,
)
from hydramind.orchestration.verification_semantic import (
    semantic_json_payload as _semantic_json_payload,
)
from hydramind.orchestration.verification_semantic import (
    semantic_results_from_payload as _semantic_results_from_payload,
)
from hydramind.orchestration.verification_semantic import (
    truncate_semantic_response as _truncate_semantic_response,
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
            return _append_provenance_failure(report, provenance)
        contract = provenance.task_contract
        results: list[VerifierResult] = []
        feedback: list[FeedbackRecord] = []
        if contract.expected_artifacts:
            result = _verify_expected_artifacts(
                self.artifact_root,
                contract,
                provenance,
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
            return _append_provenance_failure(report, provenance)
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


@dataclass(frozen=True)
class SemanticArtifactVerifierRunner:
    """LLM-as-judge rubric runner that delegates to ``ModelProvider``.

    Opt-in: the runner is a no-op unless the task's ``quality_contract`` has
    an enabled ``semantic_rubric`` with at least one check, the expected
    artifact exists, and no deterministic content check has already failed
    (deterministic-first contract). On any harness error the runner emits a
    typed degraded result and never propagates the exception.
    """

    provider: ModelProvider
    artifact_root: Path
    role: str = "verifier"
    model_hint: ModelHint = ModelHint.BALANCED
    max_tokens: int | None = 1024
    json_repair_max_tokens: int | None = 512
    max_json_repairs: int = 1
    max_chars_per_artifact: int = 24_000

    def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
        return tuple(sorted(
            ref for ref in implemented_verifier_refs(contract) if ref.startswith("artifact.semantic.")
        ))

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
            return _append_provenance_failure(report, provenance)
        contract = provenance.task_contract
        if contract.quality_contract is None:
            return report
        rubric = contract.quality_contract.semantic_rubric
        if rubric is None or not rubric.enabled or not rubric.checks:
            return report
        artifact_ref, artifact_path = _locate_existing_artifact(
            self.artifact_root, contract.expected_artifacts
        )
        if artifact_path is None:
            return _append_semantic_not_proven(
                report,
                provenance=provenance,
                artifact_ref=artifact_ref or "",
                reason="semantic_artifact_missing",
            )
        if _has_failed_deterministic_content_check(report):
            skipped_result = VerifierResult(
                evaluator_ref="artifact.semantic_rubric",
                evaluator_profile_ref=_SEMANTIC_PROFILE_REF,
                evaluator_profile_version=_SEMANTIC_PROFILE_VERSION,
                evaluator_profile_digest=_SEMANTIC_PROFILE_DIGEST,
                task_contract_ref=provenance.task_contract_ref,
                task_contract_digest=provenance.task_contract_digest,
                quality_contract_ref=provenance.quality_contract_ref,
                quality_contract_digest=provenance.quality_contract_digest,
                proof_status=VerifierProofStatus.NOT_PROVEN,
                score=None,
                artifact_refs=(artifact_ref,) if artifact_ref else (),
            )
            return report.model_copy(
                update={
                    "verifier_results": (
                        *report.verifier_results,
                        skipped_result,
                    ),
                }
            )
        text = artifact_path.read_text(encoding="utf-8", errors="replace")
        truncated = len(text) > self.max_chars_per_artifact
        artifact_text = (
            text[: self.max_chars_per_artifact] + "\n… [truncated]"
            if truncated
            else text
        )
        check_payloads = [
            {
                "name": check.name,
                "description": check.description,
                "min_score": check.min_score,
            }
            for check in rubric.checks
        ]
        prompt = render_semantic_verifier_prompt(
            artifact_ref=artifact_ref or "",
            artifact_text=artifact_text,
            checks=check_payloads,
        )
        try:
            invocation = await self.provider.complete(
                [Message(role=MessageRole.USER, content=prompt)],
                system=SEMANTIC_VERIFIER_SYSTEM,
                role=self.role,
                model_hint=self.model_hint,
                max_tokens=self.max_tokens,
            )
        except Exception as exc:  # graceful degradation — never propagate
            return _semantic_degraded_report(
                report,
                exc,
                provenance=provenance,
                artifact_ref=artifact_ref or "",
                invocations=(),
            )
        first_evidence = _semantic_invocation_evidence(
            invocation,
            trace_id=report.trace_id,
            invocation_ordinal=1,
            phase=SemanticInvocationPhase.EVALUATE,
        )
        if first_evidence is None:
            return _semantic_degraded_report(
                report,
                ValueError("semantic invocation model provenance missing"),
                provenance=provenance,
                artifact_ref=artifact_ref or "",
                invocations=(),
            )
        invocation_evidence = [first_evidence]
        try:
            payload = _semantic_json_payload(invocation.content)
        except ValueError as first_error:
            if self.max_json_repairs <= 0:
                return _semantic_degraded_report(
                    report,
                    first_error,
                    provenance=provenance,
                    artifact_ref=artifact_ref or "",
                    invocations=tuple(invocation_evidence),
                )
            try:
                repair = await self._repair_semantic_json(
                    invalid_response=invocation.content,
                    validation_error=str(first_error),
                    checks=check_payloads,
                )
            except Exception as exc:
                return _semantic_degraded_report(
                    report,
                    exc,
                    provenance=provenance,
                    artifact_ref=artifact_ref or "",
                    invocations=tuple(invocation_evidence),
                )
            repair_evidence = _semantic_invocation_evidence(
                repair,
                trace_id=report.trace_id,
                invocation_ordinal=2,
                phase=SemanticInvocationPhase.JSON_REPAIR,
            )
            if repair_evidence is None:
                return _semantic_degraded_report(
                    report,
                    ValueError("semantic repair invocation model provenance missing"),
                    provenance=provenance,
                    artifact_ref=artifact_ref or "",
                    invocations=tuple(invocation_evidence),
                )
            invocation_evidence.append(repair_evidence)
            try:
                payload = _semantic_json_payload(repair.content)
            except ValueError as repair_error:
                return _semantic_degraded_report(
                    report,
                    ValueError(
                        f"{first_error}; semantic JSON repair failed: {repair_error}"
                    ),
                    provenance=provenance,
                    artifact_ref=artifact_ref or "",
                    invocations=tuple(invocation_evidence),
                )
        new_results, new_feedback = _semantic_results_from_payload(
            payload=payload,
            checks=rubric.checks,
            node_key=report.node_key,
            artifact_ref=artifact_ref or "",
            provenance=provenance,
            invocations=tuple(invocation_evidence),
        )
        return report.model_copy(
            update={
                "verifier_results": (*report.verifier_results, *new_results),
                "feedback": (*report.feedback, *new_feedback),
            }
        )

    async def _repair_semantic_json(
        self,
        *,
        invalid_response: str,
        validation_error: str,
        checks: list[dict[str, Any]],
    ) -> InvocationResult:
        prompt = render_semantic_verifier_json_repair_prompt(
            invalid_response=_truncate_semantic_response(invalid_response),
            validation_error=validation_error,
            checks=checks,
        )
        return await self.provider.complete(
            [Message(role=MessageRole.USER, content=prompt)],
            system=SEMANTIC_VERIFIER_JSON_REPAIR_SYSTEM,
            role=self.role,
            model_hint=self.model_hint,
            max_tokens=self.json_repair_max_tokens,
        )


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
            raise ValueError(
                f"node {node.key!r} has no exact configured proof producer coverage: "
                f"required={sorted(required)}, actual={sorted(actual)}"
            )


def _append_provenance_failure(
    report: AgentReport,
    provenance: VerificationContractProvenance,
) -> AgentReport:
    if any(
        item.evaluator_ref == "task_contract.provenance"
        for item in report.verifier_results
    ):
        return report
    result = VerifierResult(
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


def _append_semantic_not_proven(
    report: AgentReport,
    *,
    provenance: VerificationContractProvenance,
    artifact_ref: str,
    reason: str,
) -> AgentReport:
    result = VerifierResult(
        evaluator_ref="artifact.semantic_rubric",
        evaluator_profile_ref=_SEMANTIC_PROFILE_REF,
        evaluator_profile_version=_SEMANTIC_PROFILE_VERSION,
        evaluator_profile_digest=_SEMANTIC_PROFILE_DIGEST,
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=VerifierProofStatus.NOT_PROVEN,
        artifact_refs=(artifact_ref,) if artifact_ref else (),
    )
    feedback = FeedbackRecord(
        source="verifier.semantic_rubric",
        message=reason,
        target_node_key=report.node_key,
        severity="error",
    )
    return report.model_copy(
        update={
            "verifier_results": (*report.verifier_results, result),
            "feedback": (*report.feedback, feedback),
        }
    )


def _semantic_invocation_evidence(
    invocation: InvocationResult,
    *,
    trace_id: str | None,
    invocation_ordinal: int,
    phase: SemanticInvocationPhase,
) -> SemanticInvocationEvidence | None:
    if not invocation.model_id or not trace_id:
        return None
    return SemanticInvocationEvidence(
        provider_id=invocation.provider_id,
        model_id=invocation.model_id,
        input_tokens=invocation.usage.input_tokens,
        output_tokens=invocation.usage.output_tokens,
        cache_creation_input_tokens=invocation.usage.cache_creation_input_tokens,
        cache_read_input_tokens=invocation.usage.cache_read_input_tokens,
        trace_id=trace_id,
        invocation_ordinal=invocation_ordinal,
        phase=phase,
    )
