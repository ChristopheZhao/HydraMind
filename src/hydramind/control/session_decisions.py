"""Decision admission helpers used inside atomic ``SessionService`` commits.

Every helper validates or mutates one in-memory session; the caller performs the
single put, so a refusal raised here leaves durable state untouched (ADR-0014).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from hydramind.control.episode_contracts import ProposedTransitionKind
from hydramind.control.gate_contracts import (
    EpisodeGateSubject,
    canonical_contract_digest,
)
from hydramind.control.gate_routes import (
    DecisionRefusedError,
    GateRoute,
    decision_refusal,
    gate_route,
)
from hydramind.control.models import (
    DecisionFact,
    EffectiveExecutionProfile,
    Gate,
    GoalWorkflowProposal,
    HumanDecision,
    NodeState,
    OrchestratorDecision,
    RuntimeSession,
)
from hydramind.control.session_gates import GateNotFoundError, find_gate
from hydramind.control.session_lifecycle import transition_session
from hydramind.control.states import (
    DecisionActorKind,
    NodeResolution,
    NodeStatus,
    OrchestratorDecisionKind,
    OrchestratorDecisionTrigger,
    SessionOrchestration,
    SessionStatus,
)

ORCHESTRATOR_ACTOR = "orchestrator"

_COMPLETION_TRIGGERS = {
    OrchestratorDecisionTrigger.READY_SET_EMPTY,
    OrchestratorDecisionTrigger.BUDGET_NEAR,
}

# The stop route each resolution trigger answers (ADR-0014 D5(b), ADR-0016).
_RESOLUTION_TRIGGERS = {
    OrchestratorDecisionTrigger.ACCEPTANCE_FAILED: GateRoute.DELIVERY_FAILED_AUTONOMOUS,
    OrchestratorDecisionTrigger.EXECUTION_FAILED: GateRoute.EXECUTION_FAILED_AUTONOMOUS,
}

InvalidTransition = Callable[[str], None]


@dataclass(frozen=True)
class AdmittedDecision:
    kind: OrchestratorDecisionKind
    gate_id: str | None


def orchestrator_facts(session: RuntimeSession) -> list[DecisionFact]:
    return [
        fact
        for fact in session.decisions
        if fact.actor_kind is DecisionActorKind.ORCHESTRATOR
    ]


def decision_for_gate(session: RuntimeSession, gate_id: str) -> DecisionFact | None:
    return next((fact for fact in session.decisions if fact.gate_id == gate_id), None)


def undecided_stops(session: RuntimeSession) -> list[tuple[Gate, NodeState]]:
    """Stops awaiting a decision, computed from gates and facts only."""

    if session.status is not SessionStatus.WAITING_GATE:
        return []
    stops: list[tuple[Gate, NodeState]] = []
    for node in session.nodes.values():
        gate = node.latest_gate()
        if (
            node.status is NodeStatus.PENDING_GATE
            and gate is not None
            and decision_for_gate(session, gate.id) is None
        ):
            stops.append((gate, node))
    return stops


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
    decision_id: str,
) -> None:
    """The initial plan is decision round 1, recorded with the session itself."""

    session.decision_rounds_used = 1
    session.decisions.append(
        DecisionFact(
            id=decision_id,
            actor_kind=DecisionActorKind.ORCHESTRATOR,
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
        raise DecisionRefusedError("declared session has no orchestrator rounds")
    if session.status not in {SessionStatus.RUNNING, SessionStatus.WAITING_GATE}:
        raise DecisionRefusedError(
            f"session status {session.status} cannot reserve a decision round"
        )
    remaining = session.decision_rounds_remaining
    profile = session.effective_execution_profile
    if remaining is None or profile is None:
        raise DecisionRefusedError("session has no admitted decision budget")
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
        raise DecisionRefusedError("declared session admits no orchestrator decision")
    if decision.round != session.decision_rounds_used:
        raise DecisionRefusedError("decision does not answer the reserved round")
    facts = orchestrator_facts(session)
    if facts and (facts[-1].round or 0) >= decision.round:
        raise DecisionRefusedError("decision round is already admitted")
    if decision.expected_base_digest != session.workflow_digest:
        raise DecisionRefusedError("decision base workflow is stale")
    if decision.complete is not None:
        if decision.revision is not None or decision.cancel_recipe_instances:
            raise DecisionRefusedError("complete cannot carry a plan change")
        if decision.trigger not in _COMPLETION_TRIGGERS:
            raise DecisionRefusedError(
                f"complete is not admissible on trigger {decision.trigger.value}"
            )
    kind = (
        OrchestratorDecisionKind.COMPLETE
        if decision.complete is not None
        else OrchestratorDecisionKind.REVISE
        if decision.revision is not None
        else OrchestratorDecisionKind.NO_CHANGE
    )
    if decision.trigger in _RESOLUTION_TRIGGERS:
        return AdmittedDecision(kind=kind, gate_id=_admit_orchestrator_resolution(session, decision))
    if decision.resolution is not None or decision.accepted_checks:
        raise DecisionRefusedError("resolution is only admissible for a failed node")
    if decision.trigger is OrchestratorDecisionTrigger.INITIAL:
        raise DecisionRefusedError("the initial plan is admitted with the session")
    if decision.gate_id is not None:
        raise DecisionRefusedError(
            f"trigger {decision.trigger.value} carries no gate decision"
        )
    if session.status is not SessionStatus.RUNNING:
        raise DecisionRefusedError(
            f"trigger {decision.trigger.value} requires a running session"
        )
    return AdmittedDecision(kind=kind, gate_id=None)


def _admit_orchestrator_resolution(
    session: RuntimeSession,
    decision: OrchestratorDecision,
) -> str:
    if decision.gate_id is None:
        raise DecisionRefusedError("failed node decision must name its gate")
    resolution = decision.resolution
    if resolution is None:
        raise DecisionRefusedError("failed node decision requires a resolution")
    gate, _node = stop_for_decision(session, decision.gate_id)
    route = admit_resolution(
        session,
        gate,
        actor_kind=DecisionActorKind.ORCHESTRATOR,
        resolution=resolution,
        accepted_checks=decision.accepted_checks,
    )
    if route is not _RESOLUTION_TRIGGERS[decision.trigger]:
        raise DecisionRefusedError(
            f"trigger {decision.trigger.value} does not answer route {route.value}"
        )
    # The orchestrator's accept completes the node (ADR-0014 D6).
    subject = gate.result.subject
    if resolution is NodeResolution.ACCEPT and (
        not isinstance(subject, EpisodeGateSubject)
        or subject.proposal.kind is not ProposedTransitionKind.COMPLETE
    ):
        raise DecisionRefusedError("accept requires a completion proposal")
    if resolution is NodeResolution.FAIL_SESSION and decision.revision is not None:
        raise DecisionRefusedError("fail_session cannot carry a plan change")
    if resolution is NodeResolution.REPLACE and decision.revision is None:
        raise DecisionRefusedError("replace requires a plan change")
    return gate.id


def stop_for_decision(session: RuntimeSession, gate_id: str) -> tuple[Gate, NodeState]:
    try:
        return find_gate(session, gate_id)
    except GateNotFoundError as exc:
        raise DecisionRefusedError(f"unknown gate {gate_id!r}") from exc


def admit_resolution(
    session: RuntimeSession,
    gate: Gate,
    *,
    actor_kind: DecisionActorKind,
    resolution: NodeResolution,
    accepted_checks: tuple[str, ...],
) -> GateRoute:
    """Refuse a resolution its stop's route row does not allow (ADR-0015 D2)."""

    if decision_for_gate(session, gate.id) is not None:
        raise DecisionRefusedError("gate already has a decision")
    route = gate_route(gate.result, session.orchestration)
    refusal = decision_refusal(
        gate.result,
        route,
        actor_kind=actor_kind,
        resolution=resolution,
        accepted_checks=accepted_checks,
    )
    if refusal is not None:
        raise DecisionRefusedError(refusal)
    node_status = session.nodes[gate.node_key].status
    if (
        session.status is not SessionStatus.WAITING_GATE
        or node_status is not NodeStatus.PENDING_GATE
    ):
        raise DecisionRefusedError(
            f"gate {gate.id!r} is not pending a decision "
            f"(session {session.status.value}, node {node_status.value})"
        )
    return route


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
        raise DecisionRefusedError("redo must keep the failed node queued")
    if resolution is NodeResolution.REPLACE and in_blueprint:
        raise DecisionRefusedError("replace must remove the failed node")
    if resolution is NodeResolution.ACCEPT and node.status is not NodeStatus.COMPLETED:
        raise DecisionRefusedError("accept must leave the node completed")


def record_fact(
    session: RuntimeSession,
    decision: OrchestratorDecision,
    *,
    decision_id: str,
    kind: OrchestratorDecisionKind,
    gate: Gate | None,
    now: datetime,
) -> DecisionFact:
    gate_id, route, proposal_digest, node_key = _stop(session, gate)
    fact = DecisionFact(
        id=decision_id,
        actor_kind=DecisionActorKind.ORCHESTRATOR,
        actor=ORCHESTRATOR_ACTOR,
        kind=kind,
        round=decision.round,
        trigger=decision.trigger,
        delta_digest=decision.delta_digest,
        base_workflow_digest=decision.expected_base_digest,
        result_workflow_digest=session.workflow_digest,
        gate_id=gate_id,
        route=route,
        proposal_digest=proposal_digest,
        node_key=node_key,
        resolution=decision.resolution,
        accepted_checks=decision.accepted_checks,
        cancel_recipe_instances=decision.cancel_recipe_instances,
        reason=decision.reason,
        decided_at=now,
    )
    session.decisions.append(fact)
    return fact


def record_human_fact(
    session: RuntimeSession,
    decision: HumanDecision,
    *,
    gate: Gate,
    base_workflow_digest: str,
    now: datetime,
) -> DecisionFact:
    """A human decision is a fact whose actor is the human; it takes no round."""

    fact = DecisionFact(
        id=decision.decision_id,
        actor_kind=DecisionActorKind.HUMAN,
        actor=decision.actor,
        kind=OrchestratorDecisionKind.NO_CHANGE,
        delta_digest=decision.content_digest,
        base_workflow_digest=base_workflow_digest,
        result_workflow_digest=session.workflow_digest,
        gate_id=gate.id,
        route=gate_route(gate.result, session.orchestration),
        proposal_digest=gate.result.proposal_digest,
        node_key=gate.node_key,
        resolution=decision.resolution,
        accepted_checks=decision.accepted_checks,
        reason=decision.reason,
        decided_at=now,
    )
    session.decisions.append(fact)
    return fact


def _stop(
    session: RuntimeSession,
    gate: Gate | None,
) -> tuple[str | None, GateRoute | None, str | None, str | None]:
    if gate is None:
        return None, None, None, None
    return (
        gate.id,
        gate_route(gate.result, session.orchestration),
        gate.result.proposal_digest,
        gate.node_key,
    )


__all__ = [
    "ORCHESTRATOR_ACTOR",
    "AdmittedDecision",
    "admit_decision",
    "admit_orchestration_mode",
    "admit_resolution",
    "check_resolution_effect",
    "decision_for_gate",
    "orchestrator_facts",
    "record_fact",
    "record_human_fact",
    "record_initial_plan",
    "reserve_round",
    "stop_for_decision",
    "undecided_stops",
]
