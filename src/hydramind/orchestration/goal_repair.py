"""Pure feedback-extraction mechanism for agent-driven repair.

These helpers are FORMATTING/MECHANISM only — they turn a verifier-failure
gate's recorded detail into feedback strings and bounded typed node facts read
from Control's durable session. They make NO repair *decision*: whether and how
to repair is the orchestrator's ``revise_plan`` output (ADR-0008). The deleted
rule repair-policy matrix is intentionally NOT reconstructed here.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict

from hydramind.control import (
    CheckStatus,
    DecisionActorKind,
    EpisodeGateSubject,
    Gate,
    GateEvaluatorResult,
    GateResult,
    NodeAttempt,
    OrchestratorDecisionTrigger,
    RuntimeSession,
    VerifierProofStatus,
    durable_interaction_id,
)
from hydramind.control.session_execution import committed_execution_facts
from hydramind.mas import AgentSpec

NODE_OUTPUT_SUMMARY_MAX_CHARS = 1200
COORDINATOR_SUMMARY_MAX_CHARS = 2000
MAX_TURN_FACTS = 16
TRUNCATION_MARKER = "...[truncated]"
# The team wire payload is never a source of replan facts; the durable
# interaction outcome is (PLAN-20261002-001 M0).
_WIRE_COLLABORATION_KEY = "collaboration"


class ReplanCheckFact(BaseModel):
    """One committed gate check fact (ADR-0015 D1), identified by ``check_id``."""

    model_config = ConfigDict(frozen=True)

    check_id: str
    category: str
    status: str
    reason_code: str


class ReplanTurnFact(BaseModel):
    """One child turn's committed gate check facts, without its transcript."""

    model_config = ConfigDict(frozen=True)

    turn_index: int
    agent_id: str
    status: str
    gate_checks: tuple[ReplanCheckFact, ...] = ()


class ReplanNodeFacts(BaseModel):
    """Bounded typed Control facts for the node whose gate triggered replan."""

    model_config = ConfigDict(frozen=True)

    node_key: str
    assignment_id: str | None = None
    execution_id: str | None = None
    trace_id: str | None = None
    actor_id: str | None = None
    agent_role: str | None = None
    gate_id: str
    gate_name: str
    gate_checks: tuple[ReplanCheckFact, ...]
    failed_verifiers: tuple[str, ...] = ()
    output_summary: str = ""
    output_truncated: bool = False
    coordinator_summary: str | None = None
    coordinator_summary_truncated: bool = False
    turn_facts: tuple[ReplanTurnFact, ...] = ()
    turn_facts_omitted: int = 0


def feedback_for_replan(gate: Gate) -> tuple[str, ...]:
    """Feedback strings read from the gate's committed check facts only."""

    feedback: list[str] = []
    for evaluator_result in gate.result.evaluator_results:
        for record in evaluator_result.feedback:
            prefix = f"{record.source}: " if record.source else ""
            feedback.append(f"{prefix}{record.message}")
    for evidence in gate.result.consumed_verifier_evidence:
        if evidence.proof_status is VerifierProofStatus.FAILED:
            feedback.append(f"{evidence.evaluator_ref}: verifier proof failed")
    subject = gate.result.subject
    if gate.execution_failed and isinstance(subject, EpisodeGateSubject):
        feedback.append(f"execution failed: {subject.proposal.reason or 'no reason given'}")
    if not feedback:
        feedback.append(f"gate {gate.name} requested replan")
    return _dedupe(feedback)


class DecisionRequest(BaseModel):
    """Typed orchestrator input naming why and for which round it is invoked."""

    model_config = ConfigDict(frozen=True)

    trigger: OrchestratorDecisionTrigger
    round: int
    rounds_remaining: int
    resolution_required_for: str | None = None


def node_facts_for_replan(session: RuntimeSession, gate: Gate) -> ReplanNodeFacts:
    """Assemble the gate node's replan facts from durable Control state only."""

    return _node_facts(session, gate.node_key, _gate_attempt(session, gate), gate.result)


def returned_node_facts(session: RuntimeSession) -> tuple[ReplanNodeFacts, ...]:
    """Facts for every node that returned since the last orchestrator decision.

    A human decision is not an orchestrator round and does not move the window.
    """

    last = next(
        (
            fact
            for fact in reversed(session.decisions)
            if fact.actor_kind is DecisionActorKind.ORCHESTRATOR
        ),
        None,
    )
    since = last.decided_at if last is not None else None
    facts: list[ReplanNodeFacts] = []
    for node in session.nodes.values():
        attempt = next(
            (
                item
                for item in reversed(node.attempts)
                if item.committed_gate_result is not None
            ),
            None,
        )
        if attempt is None or attempt.committed_gate_result is None:
            continue
        returned_at = attempt.finished_at or node.updated_at
        if since is not None and returned_at <= since:
            continue
        facts.append(
            _node_facts(session, node.key, attempt, attempt.committed_gate_result)
        )
    return tuple(facts)


def _node_facts(
    session: RuntimeSession,
    node_key: str,
    attempt: NodeAttempt | None,
    result: GateResult,
) -> ReplanNodeFacts:
    if attempt is not None:
        committed_execution_facts(session, attempt.id, require_authorized=False)
        if attempt.committed_gate_result != result:
            raise RuntimeError("feedback Gate differs from original execution facts")
    output_summary, output_truncated = _bounded(
        _output_text(attempt),
        NODE_OUTPUT_SUMMARY_MAX_CHARS,
    )
    coordinator_summary: str | None = None
    coordinator_truncated = False
    turn_facts: tuple[ReplanTurnFact, ...] = ()
    omitted = 0
    interaction = None
    if (attempt is not None and attempt.node_spec_snapshot is not None
        and attempt.node_spec_snapshot.config.get("execution_mode") == "team"):
        if attempt.assignment_id is None or attempt.node_key != node_key:
            raise RuntimeError("feedback execution assignment binding is missing or inconsistent")
        interaction_id = durable_interaction_id(session.id, node_key, attempt.assignment_id)
        interaction = session.durable_interactions.get(interaction_id)
        if interaction is not None and (
            interaction.id != interaction_id or interaction.session_id != session.id
            or interaction.node_key != node_key
            or interaction.assignment_id != attempt.assignment_id
        ):
            raise RuntimeError("feedback interaction assignment binding conflicts")
    if interaction is not None:
        outcome = interaction.outcome
        if outcome is not None and outcome.coordinator is not None:
            coordinator_summary, coordinator_truncated = _bounded(
                outcome.coordinator.summary,
                COORDINATOR_SUMMARY_MAX_CHARS,
            )
        turns = interaction.turns
        omitted = max(0, len(turns) - MAX_TURN_FACTS)
        turn_facts = tuple(
            ReplanTurnFact(
                turn_index=turn.turn_index,
                agent_id=turn.agent_id,
                status=turn.status.value,
                gate_checks=(
                    _check_facts(turn.committed_gate_result)
                    if turn.committed_gate_result is not None
                    else ()
                ),
            )
            for turn in turns[omitted:]
        )
    return ReplanNodeFacts(
        node_key=node_key,
        assignment_id=attempt.assignment_id if attempt is not None else None,
        execution_id=attempt.id if attempt is not None else None,
        trace_id=attempt.trace_id if attempt is not None else None,
        actor_id=_execution_actor(attempt),
        agent_role=(attempt.node_spec_snapshot.role if attempt is not None
                    and attempt.node_spec_snapshot is not None else None),
        gate_id=result.id,
        gate_name=_result_name(result),
        gate_checks=_check_facts(result),
        failed_verifiers=tuple(
            evidence.evaluator_ref
            for evidence in result.consumed_verifier_evidence
            if evidence.proof_status is VerifierProofStatus.FAILED
        ),
        output_summary=output_summary,
        output_truncated=output_truncated,
        coordinator_summary=coordinator_summary,
        coordinator_summary_truncated=coordinator_truncated,
        turn_facts=turn_facts,
        turn_facts_omitted=omitted,
    )


def _execution_actor(attempt: NodeAttempt | None) -> str | None:
    if attempt is None or attempt.node_spec_snapshot is None:
        return None
    spec = attempt.node_spec_snapshot
    configured = spec.config.get("mas_agent")
    return AgentSpec.model_validate(configured).id if configured is not None else spec.role


def _check_facts(result: GateResult) -> tuple[ReplanCheckFact, ...]:
    return tuple(_check_fact(item) for item in result.evaluator_results)


def _check_fact(item: GateEvaluatorResult) -> ReplanCheckFact:
    return ReplanCheckFact(
        check_id=item.evaluator_ref,
        category=item.category.value,
        status=item.status.value,
        reason_code=item.reason_code,
    )


def _result_name(result: GateResult) -> str:
    halted = next(
        (item for item in result.evaluator_results if item.status is not CheckStatus.PASSED),
        result.evaluator_results[-1],
    )
    return halted.evaluator_ref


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
