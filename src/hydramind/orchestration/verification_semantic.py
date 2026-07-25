"""Semantic verifier payload normalization and result helpers."""

from __future__ import annotations

import json
import re
from typing import Any

from hydramind.control import DecisionAction
from hydramind.control.episode_contracts import (
    AgentReport,
    FeedbackRecord,
    SemanticCheckEvidence,
    SemanticInvocationEvidence,
    VerifierProofStatus,
    VerifierResult,
)
from hydramind.control.verifier_contracts import (
    SEMANTIC_PROFILE_DIGEST,
    SEMANTIC_PROFILE_REF,
    SEMANTIC_PROFILE_VERSION,
    VerificationContractProvenance,
)

SEMANTIC_REPAIR_MAX_CHARS = 12_000


def has_failed_deterministic_content_check(report: AgentReport) -> bool:
    for result in report.verifier_results:
        if not result.evaluator_ref.startswith("artifact."):
            continue
        if result.evaluator_ref == "artifact.exists":
            continue
        if result.proof_status is not VerifierProofStatus.PROVEN:
            return True
    return False


def semantic_degraded_report(
    report: AgentReport,
    exc: Exception,
    *,
    provenance: VerificationContractProvenance,
    artifact_ref: str,
    invocations: tuple[SemanticInvocationEvidence, ...],
) -> AgentReport:
    summary = str(exc) or type(exc).__name__
    error_text = f"{type(exc).__name__}: {summary[:200]}"
    result = VerifierResult(
        evaluator_ref="artifact.semantic_rubric",
        evaluator_profile_ref=SEMANTIC_PROFILE_REF,
        evaluator_profile_version=SEMANTIC_PROFILE_VERSION,
        evaluator_profile_digest=SEMANTIC_PROFILE_DIGEST,
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=VerifierProofStatus.DEGRADED,
        score=None,
        artifact_refs=(artifact_ref,) if artifact_ref else (),
        semantic_invocations=invocations,
    )
    feedback = FeedbackRecord(
        source="verifier.semantic_rubric",
        message=f"semantic verifier unavailable: {error_text}",
        target_node_key=report.node_key,
        severity="error",
        suggested_action=None,
    )
    return report.model_copy(
        update={
            "verifier_results": (*report.verifier_results, result),
            "feedback": (*report.feedback, feedback),
        }
    )


def semantic_results_from_payload(
    *,
    payload: dict[str, Any],
    checks: tuple[Any, ...],
    node_key: str,
    artifact_ref: str,
    provenance: VerificationContractProvenance,
    invocations: tuple[SemanticInvocationEvidence, ...],
) -> tuple[list[VerifierResult], list[FeedbackRecord]]:
    requested_names = {
        check.name for check in checks if isinstance(check.name, str) and check.name
    }
    by_name = semantic_items_by_name(
        payload=payload, requested_names=requested_names
    )
    new_results: list[VerifierResult] = []
    new_feedback: list[FeedbackRecord] = []
    for check in checks:
        result_name = f"artifact.semantic.{check.name}"
        item = by_name.get(check.name)
        if item is None:
            verifier_result = VerifierResult(
                evaluator_ref=result_name,
                evaluator_profile_ref=SEMANTIC_PROFILE_REF,
                evaluator_profile_version=SEMANTIC_PROFILE_VERSION,
                evaluator_profile_digest=SEMANTIC_PROFILE_DIGEST,
                task_contract_ref=provenance.task_contract_ref,
                task_contract_digest=provenance.task_contract_digest,
                quality_contract_ref=provenance.quality_contract_ref,
                quality_contract_digest=provenance.quality_contract_digest,
                proof_status=VerifierProofStatus.NOT_PROVEN,
                score=None,
                artifact_refs=(artifact_ref,) if artifact_ref else (),
                semantic_check=SemanticCheckEvidence(
                    check_ref=check.name,
                    criterion=check.description,
                    min_score=check.min_score,
                ),
                semantic_invocations=invocations,
            )
            new_results.append(verifier_result)
            new_feedback.append(
                FeedbackRecord(
                    source="verifier.semantic_rubric",
                    message=(
                        f"semantic check {check.name!r} failed: "
                        "missing from judge response"
                    ),
                    target_node_key=node_key,
                    severity="error",
                    suggested_action=DecisionAction.REVISE,
                )
            )
            continue
        score = semantic_coerce_score(item.get("score"))
        comment_raw = item.get("comment")
        comment = comment_raw if isinstance(comment_raw, str) else ""
        passed_raw = item.get("passed")
        score_passes = score is not None and score >= check.min_score
        judge_says_passed = isinstance(passed_raw, bool) and passed_raw
        score_judge_mismatch = (
            score is not None
            and isinstance(passed_raw, bool)
            and judge_says_passed != score_passes
        )
        proof_status = (
            VerifierProofStatus.NOT_PROVEN
            if score is None or not isinstance(passed_raw, bool) or score_judge_mismatch
            else VerifierProofStatus.PROVEN
            if score_passes
            else VerifierProofStatus.FAILED
        )
        new_results.append(
            VerifierResult(
                evaluator_ref=result_name,
                evaluator_profile_ref=SEMANTIC_PROFILE_REF,
                evaluator_profile_version=SEMANTIC_PROFILE_VERSION,
                evaluator_profile_digest=SEMANTIC_PROFILE_DIGEST,
                task_contract_ref=provenance.task_contract_ref,
                task_contract_digest=provenance.task_contract_digest,
                quality_contract_ref=provenance.quality_contract_ref,
                quality_contract_digest=provenance.quality_contract_digest,
                proof_status=proof_status,
                score=score,
                artifact_refs=(artifact_ref,) if artifact_ref else (),
                semantic_check=SemanticCheckEvidence(
                    check_ref=check.name,
                    criterion=check.description,
                    min_score=check.min_score,
                    judge_passed=(passed_raw if isinstance(passed_raw, bool) else None),
                    score_judge_mismatch=score_judge_mismatch,
                    comment=comment,
                ),
                semantic_invocations=invocations,
            )
        )
        if proof_status is not VerifierProofStatus.PROVEN:
            new_feedback.append(
                FeedbackRecord(
                    source="verifier.semantic_rubric",
                    message=(
                        f"semantic check {check.name!r} failed: "
                        f"{comment or 'score missing or below min_score'}"
                    ),
                    target_node_key=node_key,
                    severity="error",
                    suggested_action=DecisionAction.REVISE,
                )
            )
    return new_results, new_feedback


def semantic_items_by_name(
    *,
    payload: dict[str, Any],
    requested_names: set[str],
) -> dict[str, dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for key in ("checks", "results", "rubric_results"):
        semantic_collect_items(
            payload.get(key),
            by_name=by_name,
            requested_names=requested_names,
        )
    semantic_collect_items(
        payload,
        by_name=by_name,
        requested_names=requested_names,
    )
    return by_name


def semantic_collect_items(
    raw: Any,
    *,
    by_name: dict[str, dict[str, Any]],
    requested_names: set[str],
) -> None:
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if isinstance(name, str) and name in requested_names:
                by_name.setdefault(name, item)
        return
    if isinstance(raw, dict):
        for name in requested_names:
            item = raw.get(name)
            if isinstance(item, dict):
                normalized = dict(item)
                normalized["name"] = name
                by_name.setdefault(name, normalized)


def semantic_coerce_score(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        value = float(raw)
        return value if 0.0 <= value <= 1.0 else None
    if isinstance(raw, str):
        try:
            value = float(raw)
            return value if 0.0 <= value <= 1.0 else None
        except ValueError:
            return None
    return None


CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9]*\s*(.*?)\s*```", re.DOTALL)


def semantic_strip_code_fences(content: str) -> str:
    match = CODE_FENCE_RE.search(content)
    if match is not None:
        return match.group(1)
    return content


def semantic_json_payload(content: str) -> dict[str, Any]:
    try:
        return semantic_strict_json_object(content)
    except ValueError:
        return semantic_strict_json_object(semantic_strip_code_fences(content))


def semantic_strict_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if not text:
        raise ValueError("semantic verifier returned empty content")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        embedded = semantic_embedded_json_object(text)
        if embedded is not None:
            return embedded
        raise ValueError(
            f"semantic verifier returned non-JSON content: {exc.msg}"
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError("semantic verifier response must be a JSON object")
    return payload


def semantic_embedded_json_object(content: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    for index, char in enumerate(content):
        if char != "{":
            continue
        try:
            payload, _end = decoder.raw_decode(content[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def truncate_semantic_response(content: str) -> str:
    if len(content) <= SEMANTIC_REPAIR_MAX_CHARS:
        return content
    return content[:SEMANTIC_REPAIR_MAX_CHARS] + "\n...[truncated]"
