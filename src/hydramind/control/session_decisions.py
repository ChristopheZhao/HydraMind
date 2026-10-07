"""Orchestrator decision admission helpers used inside atomic ``SessionService`` commits.

Every helper validates or mutates one in-memory session; the caller performs the
single put, so a refusal raised here leaves durable state untouched (ADR-0014).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from hydramind.control.episode_contracts import ProposedTransitionKind, VerifierProofStatus
from hydramind.control.gate_contracts import (
    EpisodeGateSubject,
    GateResult,
    canonical_contract_digest,
)
from hydramind.control.models import (
    EffectiveExecutionProfile,
    GateDecisionInput,
    GoalWorkflowProposal,
    OrchestratorDecision,
    OrchestratorDecisionFact,
    RuntimeSession,
)
from hydramind.control.session_gates import GateNotFoundError, find_gate
from hydramind.control.session_lifecycle import transition_session
from hydramind.control.states import (
    DecisionAction,
    NodeResolution,
    NodeStatus,
    OrchestratorDecisionKind,
    OrchestratorDecisionTrigger,
    SessionOrchestration,
    SessionStatus,
)
from hydramind.control.verifier_contracts import (
    ARTIFACT_PROFILE_REF,
    CONTAINMENT_PROFILE_REF,
    PROVENANCE_PROFILE_REF,
)

ORCHESTRATOR_ACTOR = "orchestrator"

_RESOLUTION_ACTIONS = {
    NodeResolution.REDO: DecisionAction.REVISE,
    NodeResolution.REPLACE: DecisionAction.REVISE,
    NodeResolution.ACCEPT: DecisionAction.APPROVE,
    NodeResolution.FAIL_SESSION: DecisionAction.REJECT,
}
# Declared deterministic delivery checks (ADR-0014 D8 class III); trigger (b) source.
_DELIVERY_CHECK_PROFILE_REFS = frozenset(
    {ARTIFACT_PROFILE_REF, CONTAINMENT_PROFILE_REF, PROVENANCE_PROFILE_REF}
)
_COMPLETION_TRIGGERS = {
    OrchestratorDecisionTrigger.READY_SET_EMPTY,
    OrchestratorDecisionTrigger.BUDGET_NEAR,
}

InvalidTransition = Callable[[str], None]


class OrchestratorDecisionRefusedError(ValueError):
    """An orchestrator decision is inadmissible; nothing was written."""


@dataclass(frozen=True)
class AdmittedDecision:
    kind: OrchestratorDecisionKind
    gate_input: GateDecisionInput | None


def delivery_check_failed(result: GateResult) -> bool:
    """Trigger (b): a declared deterministic delivery check failed.

    Only the listed deterministic profiles count; any other verdict, including an
    LLM judgement, is never a trigger source (owner ruling 2026-10-05).
    """

    return any(
        evidence.proof_status is VerifierProofStatus.FAILED
        and evidence.evaluator_profile_ref in _DELIVERY_CHECK_PROFILE_REFS
        for evidence in result.consumed_verifier_evidence
    )


def admit_orchestration_mode(
    orchestration: object,
    *,
    expected: SessionOrchestration,
    profile: EffectiveExecutionProfile | None,
) -> None:
    if not isinstance(orchestration, SessionOrchestration):
        raise ValueError("session orchestration mode must be declared explicitly")
    if orchestration is not expected:
        raise ValueError(
            f"session orchestration {orchestration.value!r} does not match "
            f"a {expected.value} admission"
        )
    budget = profile.max_decision_rounds if profile is not None else None
    if orchestration is SessionOrchestration.AUTONOMOUS and budget is None:
        raise ValueError(
            "autonomous session requires max_decision_rounds and "
            "decision_rounds_threshold in its execution profile"
        )
    if orchestration is SessionOrchestration.DECLARED and budget is not None:
        raise ValueError("declared session cannot carry a decision-round budget")


def record_initial_plan(
    session: RuntimeSession,
    proposal: GoalWorkflowProposal,
    *,
    now: datetime,
) -> None:
    """The initial plan is decision round 1, recorded with the session itself."""

    session.decision_rounds_used = 1
    session.orchestrator_decisions.append(
        OrchestratorDecisionFact(
            actor=ORCHESTRATOR_ACTOR,
            kind=OrchestratorDecisionKind.PLAN,
            round=1,
            trigger=OrchestratorDecisionTrigger.INITIAL,
            delta_digest=canonical_contract_digest(proposal.model_dump(mode="json")),
            result_workflow_digest=session.workflow_digest,
            decided_at=now,
        )
    )


def reserve_round(
    session: RuntimeSession,
    *,
    now: datetime,
    invalid_transition: InvalidTransition,
) -> None:
    if session.orchestration is not SessionOrchestration.AUTONOMOUS:
        raise OrchestratorDecisionRefusedError("declared session has no orchestrator rounds")
    if session.status not in {SessionStatus.RUNNING, SessionStatus.WAITING_GATE}:
        raise OrchestratorDecisionRefusedError(
            f"session status {session.status} cannot reserve a decision round"
        )
    remaining = session.decision_rounds_remaining
    profile = session.effective_execution_profile
    if remaining is None or profile is None:
        raise OrchestratorDecisionRefusedError("session has no admitted decision budget")
    if remaining == 0:
        transition_session(
            session,
            SessionStatus.FAILED,
            now=now,
            invalid_transition=invalid_transition,
        )
        session.error_message = (
            "orchestrator decision budget exhausted: "
            f"{profile.max_decision_rounds} rounds used"
        )
    else:
        session.decision_rounds_used += 1
    session.updated_at = now


def admit_decision(
    session: RuntimeSession,
    decision: OrchestratorDecision,
) -> AdmittedDecision:
    """Validate a decision against the reserved round before any mutation."""

    if session.orchestration is not SessionOrchestration.AUTONOMOUS:
        raise OrchestratorDecisionRefusedError("declared session admits no orchestrator decision")
    if decision.round != session.decision_rounds_used:
        raise OrchestratorDecisionRefusedError("decision does not answer the reserved round")
    facts = session.orchestrator_decisions
    if facts and facts[-1].round >= decision.round:
        raise OrchestratorDecisionRefusedError("decision round is already admitted")
    if decision.expected_base_digest != session.workflow_digest:
        raise OrchestratorDecisionRefusedError("decision base workflow is stale")
    if decision.complete is not None:
        if decision.revision is not None:
            raise OrchestratorDecisionRefusedError("complete cannot carry a plan change")
        if decision.trigger not in _COMPLETION_TRIGGERS:
            raise OrchestratorDecisionRefusedError(
                f"complete is not admissible on trigger {decision.trigger.value}"
            )
    kind = (
        OrchestratorDecisionKind.COMPLETE
        if decision.complete is not None
        else OrchestratorDecisionKind.REVISE
        if decision.revision is not None
        else OrchestratorDecisionKind.NO_CHANGE
    )
    if decision.trigger is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED:
        return AdmittedDecision(kind=kind, gate_input=_resolution_gate_input(session, decision))
    if decision.resolution is not None:
        raise OrchestratorDecisionRefusedError("resolution is only admissible for a failed node")
    if decision.trigger is OrchestratorDecisionTrigger.HUMAN_REPLAN:
        human = decision.human_decision
        if (
            human is None
            or human.action is not DecisionAction.REPLAN
            or human.gate_id != decision.gate_id
        ):
            raise OrchestratorDecisionRefusedError("human replan requires the human REPLAN decision")
        return AdmittedDecision(kind=kind, gate_input=human)
    if decision.trigger is OrchestratorDecisionTrigger.INITIAL:
        raise OrchestratorDecisionRefusedError("the initial plan is admitted with the session")
    if decision.gate_id is not None or decision.human_decision is not None:
        raise OrchestratorDecisionRefusedError(
            f"trigger {decision.trigger.value} carries no gate decision"
        )
    if session.status is not SessionStatus.RUNNING:
        raise OrchestratorDecisionRefusedError(
            f"trigger {decision.trigger.value} requires a running session"
        )
    return AdmittedDecision(kind=kind, gate_input=None)


def _resolution_gate_input(
    session: RuntimeSession,
    decision: OrchestratorDecision,
) -> GateDecisionInput:
    if decision.human_decision is not None or decision.gate_id is None:
        raise OrchestratorDecisionRefusedError("acceptance failure decision must name its gate")
    try:
        gate, _node = find_gate(session, decision.gate_id)
    except GateNotFoundError as exc:
        raise OrchestratorDecisionRefusedError(f"unknown gate {decision.gate_id!r}") from exc
    if gate.decision is not None:
        raise OrchestratorDecisionRefusedError("gate already has a decision")
    if not delivery_check_failed(gate.result):
        raise OrchestratorDecisionRefusedError("gate is not a delivery check failure")
    resolution = decision.resolution
    if resolution is None:
        raise OrchestratorDecisionRefusedError("acceptance failure decision requires a resolution")
    if resolution is NodeResolution.FAIL_SESSION and decision.revision is not None:
        raise OrchestratorDecisionRefusedError("fail_session cannot carry a plan change")
    if resolution is NodeResolution.ACCEPT:
        subject = gate.result.subject
        if (
            not isinstance(subject, EpisodeGateSubject)
            or subject.proposal.kind is not ProposedTransitionKind.COMPLETE
        ):
            raise OrchestratorDecisionRefusedError("accept requires a completion proposal")
    if resolution is NodeResolution.REPLACE and decision.revision is None:
        raise OrchestratorDecisionRefusedError("replace requires a plan change")
    return GateDecisionInput(
        gate_id=gate.id,
        action=_RESOLUTION_ACTIONS[resolution],
        actor=ORCHESTRATOR_ACTOR,
        rationale=decision.reason,
        payload={"resolution": resolution.value, "decision_round": decision.round},
    )


def check_resolution_effect(
    session: RuntimeSession,
    decision: OrchestratorDecision,
) -> None:
    """The applied plan change must not contradict the resolution."""

    resolution = decision.resolution
    if resolution is None or decision.gate_id is None:
        return
    _gate, node = find_gate(session, decision.gate_id)
    in_blueprint = any(spec.key == node.key for spec in session.workflow_blueprint.nodes)
    if resolution is NodeResolution.REDO and not (
        in_blueprint and node.status is NodeStatus.QUEUED
    ):
        raise OrchestratorDecisionRefusedError("redo must keep the failed node queued")
    if resolution is NodeResolution.REPLACE and in_blueprint:
        raise OrchestratorDecisionRefusedError("replace must remove the failed node")
    if resolution is NodeResolution.ACCEPT and node.status is not NodeStatus.COMPLETED:
        raise OrchestratorDecisionRefusedError("accept must leave the node completed")


def record_fact(
    session: RuntimeSession,
    decision: OrchestratorDecision,
    *,
    kind: OrchestratorDecisionKind,
    gate_decision_id: str | None,
    node_key: str | None,
    now: datetime,
) -> None:
    # A human REPLAN records the human as the actor (ADR-0014 D6).
    human = decision.human_decision
    session.orchestrator_decisions.append(
        OrchestratorDecisionFact(
            actor=human.actor if human is not None else ORCHESTRATOR_ACTOR,
            kind=kind,
            round=decision.round,
            trigger=decision.trigger,
            delta_digest=decision.delta_digest,
            base_workflow_digest=decision.expected_base_digest,
            result_workflow_digest=session.workflow_digest,
            node_key=node_key,
            resolution=decision.resolution,
            gate_decision_id=gate_decision_id,
            decided_at=now,
        )
    )


__all__ = [
    "ORCHESTRATOR_ACTOR",
    "AdmittedDecision",
    "OrchestratorDecisionRefusedError",
    "admit_decision",
    "admit_orchestration_mode",
    "check_resolution_effect",
    "delivery_check_failed",
    "record_fact",
    "record_initial_plan",
    "reserve_round",
]
