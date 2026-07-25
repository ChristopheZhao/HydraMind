"""Pure feedback-extraction mechanism for agent-driven repair.

These helpers are FORMATTING/MECHANISM only — they turn a verifier-failure
gate's recorded detail into feedback strings. They make NO repair *decision*:
whether and how to repair is the planner agent's ``revise_plan`` output
(ADR-0008). The deleted rule repair-policy matrix is intentionally NOT
reconstructed here.
"""

from __future__ import annotations

from typing import Any

from hydramind.control import Gate, VerifierProofStatus


def feedback_for_replan(
    gate: Gate,
    payload: dict[str, Any],
) -> tuple[str, ...]:
    feedback: list[str] = []
    _extend_feedback(feedback, payload.get("feedback"))
    _extend_feedback(feedback, payload.get("feedback_refs"))
    for evaluator_result in gate.result.evaluator_results:
        for record in evaluator_result.feedback:
            prefix = f"{record.source}: " if record.source else ""
            feedback.append(f"{prefix}{record.message}")
    for evidence in gate.result.consumed_verifier_evidence:
        if evidence.proof_status is VerifierProofStatus.FAILED:
            feedback.append(f"{evidence.evaluator_ref}: verifier proof failed")
    if not feedback:
        feedback.append(f"gate {gate.name} requested replan")
    return _dedupe(feedback)


def gate_has_failed_verifiers(gate: Gate) -> bool:
    return any(
        evidence.proof_status is VerifierProofStatus.FAILED
        for evidence in gate.result.consumed_verifier_evidence
    )


def _extend_feedback(items: list[str], raw: Any) -> None:
    if raw is None:
        return
    if isinstance(raw, str):
        items.append(raw)
        return
    if isinstance(raw, list | tuple):
        for item in raw:
            if isinstance(item, str):
                items.append(item)


def _dedupe(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        stripped = item.strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        out.append(stripped)
    return tuple(out)
