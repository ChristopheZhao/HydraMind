"""Pure feedback-extraction mechanism for agent-driven repair.

These helpers are FORMATTING/MECHANISM only — they turn a verifier-failure
gate's recorded detail into feedback strings and bounded typed node facts read
from Control's durable session. They make NO repair *decision*: whether and how
to repair is the orchestrator's ``revise_plan`` output (ADR-0008). The deleted
rule repair-policy matrix is intentionally NOT reconstructed here.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict

from hydramind.control import (
    EpisodeGateSubject,
    Gate,
    NodeAttempt,
    RuntimeSession,
    VerifierProofStatus,
    durable_interaction_id,
)

NODE_OUTPUT_SUMMARY_MAX_CHARS = 1200
COORDINATOR_SUMMARY_MAX_CHARS = 2000
MAX_TURN_VERDICTS = 16
TRUNCATION_MARKER = "...[truncated]"
# The team wire payload is never a source of replan facts; the durable
# interaction outcome is (PLAN-20261002-001 M0).
_WIRE_COLLABORATION_KEY = "collaboration"


class ReplanTurnVerdict(BaseModel):
    """One child turn's committed gate verdict, without its transcript."""

    model_config = ConfigDict(frozen=True)

    turn_index: int
    agent_id: str
    status: str
    gate_verdict: str | None = None


class ReplanNodeFacts(BaseModel):
    """Bounded typed Control facts for the node whose gate triggered replan."""

    model_config = ConfigDict(frozen=True)

    node_key: str
    gate_id: str
    gate_name: str
    gate_verdict: str
    failed_verifiers: tuple[str, ...] = ()
    output_summary: str = ""
    output_truncated: bool = False
    coordinator_summary: str | None = None
    coordinator_summary_truncated: bool = False
    turn_verdicts: tuple[ReplanTurnVerdict, ...] = ()
    turn_verdicts_omitted: int = 0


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


def node_facts_for_replan(session: RuntimeSession, gate: Gate) -> ReplanNodeFacts:
    """Assemble the gate node's replan facts from durable Control state only."""

    node_key = gate.node_key
    output_summary, output_truncated = _bounded(
        _output_text(_gate_attempt(session, gate)),
        NODE_OUTPUT_SUMMARY_MAX_CHARS,
    )
    coordinator_summary: str | None = None
    coordinator_truncated = False
    turn_verdicts: tuple[ReplanTurnVerdict, ...] = ()
    omitted = 0
    interaction = session.durable_interactions.get(
        durable_interaction_id(session.id, node_key)
    )
    if interaction is not None:
        outcome = interaction.outcome
        if outcome is not None and outcome.coordinator is not None:
            coordinator_summary, coordinator_truncated = _bounded(
                outcome.coordinator.summary,
                COORDINATOR_SUMMARY_MAX_CHARS,
            )
        turns = interaction.turns
        omitted = max(0, len(turns) - MAX_TURN_VERDICTS)
        turn_verdicts = tuple(
            ReplanTurnVerdict(
                turn_index=turn.turn_index,
                agent_id=turn.agent_id,
                status=turn.status.value,
                gate_verdict=(
                    turn.committed_gate_result.verdict.value
                    if turn.committed_gate_result is not None
                    else None
                ),
            )
            for turn in turns[omitted:]
        )
    return ReplanNodeFacts(
        node_key=node_key,
        gate_id=gate.id,
        gate_name=gate.name,
        gate_verdict=gate.result.verdict.value,
        failed_verifiers=tuple(
            evidence.evaluator_ref
            for evidence in gate.result.consumed_verifier_evidence
            if evidence.proof_status is VerifierProofStatus.FAILED
        ),
        output_summary=output_summary,
        output_truncated=output_truncated,
        coordinator_summary=coordinator_summary,
        coordinator_summary_truncated=coordinator_truncated,
        turn_verdicts=turn_verdicts,
        turn_verdicts_omitted=omitted,
    )


def gate_has_failed_verifiers(gate: Gate) -> bool:
    return any(
        evidence.proof_status is VerifierProofStatus.FAILED
        for evidence in gate.result.consumed_verifier_evidence
    )


def _gate_attempt(session: RuntimeSession, gate: Gate) -> NodeAttempt | None:
    node = session.nodes.get(gate.node_key)
    if node is None or not node.attempts:
        return None
    subject = gate.result.subject
    if isinstance(subject, EpisodeGateSubject):
        for attempt in node.attempts:
            if attempt.id == subject.execution_id:
                return attempt
    return node.attempts[-1]


def _output_text(attempt: NodeAttempt | None) -> str:
    if attempt is None:
        return ""
    output = (
        attempt.admitted_outcome.report.output
        if attempt.admitted_outcome is not None
        else attempt.output
    )
    facts = {
        key: value
        for key, value in output.items()
        if key != _WIRE_COLLABORATION_KEY
    }
    if not facts:
        return ""
    return json.dumps(facts, ensure_ascii=False, sort_keys=True, default=str)


def _bounded(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[: limit - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER, True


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
