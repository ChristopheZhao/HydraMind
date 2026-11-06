"""Mandatory deterministic episode checks, without routing or state mutation."""

from __future__ import annotations

from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.gate_contracts import (
    CheckCategory,
    CheckStatus,
    EpisodeGateSubject,
    GateEvaluatorResult,
    GateResult,
    canonical_contract_digest,
)
from hydramind.control.interaction_state import (
    DurableInteraction,
    DurableTurn,
    TurnStatus,
    durable_interaction_id,
)
from hydramind.control.models import RuntimeSession, WorkflowNodeSpec
from hydramind.control.verifier_contracts import verifier_occurrence_issue


def node_spec_digest(spec: WorkflowNodeSpec) -> str:
    return canonical_contract_digest(spec.model_dump(mode="json"))


def _fact(
    name: str, reason: str, *, status: CheckStatus = CheckStatus.FAILED,
    category: CheckCategory = CheckCategory.LEGALITY,
    evidence_refs: tuple[str, ...] = (), proof_ids: tuple[str, ...] = (),
) -> GateEvaluatorResult:
    ref = f"hydramind.gate.{name.split(':', 1)[0]}"
    return GateEvaluatorResult(
        evaluator_ref=name, contract_ref=ref, contract_version="1",
        contract_digest=canonical_contract_digest({"ref": ref, "version": "1"}),
        category=category, status=status, reason_code=reason,
        evidence_refs=evidence_refs, consumed_verifier_result_ids=proof_ids,
    )


def mandatory_episode_checks(
    session: RuntimeSession, node_key: str, outcome: ExecutionEpisodeOutcome,
) -> tuple[GateEvaluatorResult, ...]:
    facts: list[GateEvaluatorResult] = []
    if outcome.tool_permission_violations:
        facts.append(_fact("tool_permissions", "tool_call_not_permitted",
                           evidence_refs=(outcome.trace_id,)))
    facts.extend(committed_child_legality_checks(session, node_key, outcome.execution_id))
    issue = verifier_occurrence_issue(session, node_key, outcome)
    if issue is not None:
        facts.append(_fact(
            "verifier_occurrence", issue, status=CheckStatus.UNVERIFIABLE,
            category=CheckCategory.DELIVERY, evidence_refs=(outcome.trace_id,),
            proof_ids=tuple(item.result_id for item in outcome.verifier_evidence),
        ))
    return tuple(facts)


def committed_child_legality_checks(
    session: RuntimeSession, node_key: str, execution_id: str,
) -> tuple[GateEvaluatorResult, ...]:
    """Read refusals for this node's admitted task, including a crashed parent."""
    node = session.nodes[node_key]
    current = next((item for item in node.attempts if item.id == execution_id), None)
    if current is None:
        return ()  # A child episode does not inherit its siblings' checks.
    if current.assignment_id is None:
        raise RuntimeError("execution assignment binding is missing")
    interaction_id = durable_interaction_id(session.id, node_key, current.assignment_id)
    interaction = session.durable_interactions.get(interaction_id)
    if interaction is None:
        return ()
    if (
        interaction.id != interaction_id or interaction.session_id != session.id
        or interaction.node_key != node_key
        or interaction.assignment_id != current.assignment_id
    ):
        raise RuntimeError("child interaction assignment binding conflicts")
    digest = node_spec_digest(session.workflow_blueprint.node_spec(node_key))
    facts: list[GateEvaluatorResult] = []
    for turn in interaction.turns:
        gate = turn.committed_gate_result
        if gate is None or not any(
            fact.category is CheckCategory.LEGALITY and fact.status is CheckStatus.FAILED
            for fact in gate.evaluator_results
        ):
            continue
        parent = next((item for item in node.attempts if item.id == turn.parent_execution_id), None)
        valid = (
            parent is not None and parent.node_key == node_key
            and parent.assignment_id == current.assignment_id
            and parent.node_spec_digest == current.node_spec_digest == digest
            and interaction.id == interaction_id and interaction.session_id == session.id
            and interaction.node_key == node_key
            and _child_source_matches(session, interaction, turn)
        )
        facts.append(_fact(
            f"child_legality:{turn.id}",
            "committed_child_legality_failed" if valid else "child_legality_source_not_proven",
            status=CheckStatus.FAILED if valid else CheckStatus.UNVERIFIABLE,
            evidence_refs=(gate.id, turn.admitted_outcome_digest or "missing-child-outcome"),
        ))
    return tuple(facts)


def _child_source_matches(
    session: RuntimeSession, interaction: DurableInteraction, turn: DurableTurn,
) -> bool:
    outcome, gate = turn.admitted_outcome, turn.committed_gate_result
    if outcome is None or gate is None or len(outcome.proposed_transitions) != 1:
        return False
    try:
        GateResult.model_validate_json(gate.model_dump_json(), strict=True)
    except ValueError:
        return False
    subject = gate.subject
    return (
        turn.status is TurnStatus.FAILED
        and turn.interaction_id == interaction.id
        and turn.id == f"turn-{interaction.id}-{turn.turn_index}"
        and turn.attempt_id == f"attempt-{interaction.id}-{turn.turn_index}-{turn.parent_execution_id}"
        and outcome.canonical_digest() == turn.admitted_outcome_digest
        and outcome.session_id == session.id and outcome.node_key == interaction.node_key
        and outcome.execution_id == turn.attempt_id and outcome.trace_id == turn.trace_id
        and outcome.harness_id == turn.harness_id
        and outcome.report.node_key == outcome.node_key
        and outcome.report.execution_id == outcome.execution_id
        and outcome.report.trace_id == outcome.trace_id
        and outcome.report.harness_id == outcome.harness_id
        and outcome.report.lease_token == outcome.lease_token
        and isinstance(subject, EpisodeGateSubject)
        and subject.session_id == session.id and subject.node_key == interaction.node_key
        and subject.execution_id == outcome.execution_id and subject.trace_id == outcome.trace_id
        and subject.outcome_digest == turn.admitted_outcome_digest
        and subject.proposal == outcome.proposed_transitions[0]
        and gate.gate_policy == turn.gate_policy
    )
