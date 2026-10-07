"""Orchestrator decision loop for autonomous sessions (ADR-0014 M1).

Mechanism only: it invokes the orchestrator at the D5 triggers, reserves the
round first, and submits the orchestrator's typed output to Control. It never
chooses a resolution, a requeue or completion itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from hydramind.control import (
    ControlPlane,
    DecisionAction,
    Gate,
    GateDecisionInput,
    GateRoute,
    InvalidTransitionError,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionRefusedError,
    OrchestratorDecisionTrigger,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionStatus,
)
from hydramind.control.gate_contracts import canonical_contract_digest
from hydramind.control.session_gates import find_gate
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.mas import UnexecutedProtocolError
from hydramind.observability import Emitter, ObservationEvent, ObservationEventKind
from hydramind.orchestration.agent import OrchestratorAgent, SessionCompletionRefusedError
from hydramind.orchestration.goal_agent_factory import GoalSessionAgent
from hydramind.orchestration.goal_repair import (
    DecisionRequest,
    feedback_for_replan,
    returned_node_facts,
)
from hydramind.orchestration.goal_session_state import GoalSessionState
from hydramind.orchestration.planning import (
    ORCHESTRATOR_INVOCATION_KEY,
    ORCHESTRATOR_ROLE,
    ExecutionPlan,
    PlanDelta,
    PlannerProvider,
)
from hydramind.orchestration.planning_invocation import PlannerOutputError

# Only explicit refusals of the orchestrator's output consume a round and loop;
# every other exception is a defect and propagates (never swallowed).
_REFUSALS = (OrchestratorDecisionRefusedError, InvalidTransitionError)

AgentForSessionFn = Callable[[str], Awaitable[GoalSessionAgent]]


def decision_trigger(decision: RuntimeDecision) -> OrchestratorDecisionTrigger | None:
    """Map one returned run decision to the D5 trigger it raises, if any."""

    if decision.kind is RuntimeDecisionKind.READY_SET_EMPTY:
        return OrchestratorDecisionTrigger.READY_SET_EMPTY
    if decision.kind is RuntimeDecisionKind.CONTINUE:
        return OrchestratorDecisionTrigger.BUDGET_NEAR
    if (
        decision.kind is RuntimeDecisionKind.AWAIT_GATE
        and decision.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    ):
        return OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
    return None


class GoalDecisionRuntime:
    """Runs reserved orchestrator rounds until one is admitted or the budget ends."""

    def __init__(
        self,
        *,
        control: ControlPlane,
        planner: PlannerProvider,
        session_state: GoalSessionState,
        agent_for_session: AgentForSessionFn,
        validate_candidate: Callable[[ExecutionPlan], None],
        emitter: Emitter | None = None,
    ) -> None:
        self._control = control
        self._agent_for_session = agent_for_session
        self._planner = planner
        self._session_state = session_state
        self._validate_candidate = validate_candidate
        self._emitter = emitter

    async def run(
        self,
        session_id: str,
        *,
        execution_owner: str | None = None,
        lease_ttl_seconds: int = 300,
        lease_heartbeat_interval_seconds: float | None = None,
    ) -> RuntimeDecision:
        """Run nodes; invoke the orchestrator only at the ADR-0014 D5 triggers."""

        while True:
            agent = await self._agent_for_session(session_id)
            decision = await agent.run_session(
                session_id,
                execution_owner=execution_owner,
                lease_ttl_seconds=lease_ttl_seconds,
                lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
            )
            trigger = decision_trigger(decision)
            if trigger is None:
                return decision
            decision = await self.decide(session_id, trigger, gate=decision.gate)
            if decision.kind is not RuntimeDecisionKind.CONTINUE:
                return decision

    async def resume(
        self,
        session_id: str,
        decision: GateDecisionInput,
    ) -> RuntimeDecision:
        """Apply a human gate decision; a human REPLAN is an orchestrator round."""

        await self._agent_for_session(session_id)
        if decision.action is DecisionAction.REPLAN:
            session = await self._control.service.get_session(session_id)
            gate, _node = find_gate(session, decision.gate_id)
            applied = await self.decide(
                session_id,
                OrchestratorDecisionTrigger.HUMAN_REPLAN,
                gate=gate,
                human_decision=decision,
            )
        else:
            applied = await self._control.apply_decision(session_id, decision)
        if applied.kind is not RuntimeDecisionKind.CONTINUE:
            return applied
        return await self.run(session_id)

    async def decide(
        self,
        session_id: str,
        trigger: OrchestratorDecisionTrigger,
        *,
        gate: Gate | None = None,
        human_decision: GateDecisionInput | None = None,
    ) -> RuntimeDecision:
        node_key = gate.node_key if gate is not None else None
        while True:
            session = await self._control.reserve_decision_round(session_id)
            if session.status is SessionStatus.FAILED:
                return _failed(session, node_key)
            request = DecisionRequest(
                trigger=trigger,
                round=session.decision_rounds_used,
                rounds_remaining=session.decision_rounds_remaining or 0,
                resolution_required_for=(
                    node_key
                    if trigger is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
                    else None
                ),
            )
            invocation: object = None
            try:
                try:
                    delta = await self._revise(session, request, gate, human_decision)
                except PlannerOutputError as exc:
                    # Unparseable orchestrator output is a refused round; any
                    # other planning error is a defect and propagates.
                    raise OrchestratorDecisionRefusedError(str(exc)) from exc
                invocation = delta.metadata.get(ORCHESTRATOR_INVOCATION_KEY)
                decision = self._decision(session, request, delta, gate, human_decision)
                result = await self._control.consume_orchestrator_decision(
                    session_id, decision
                )
            except _REFUSALS as exc:
                await self.emit(
                    ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED,
                    session_id,
                    request,
                    invocation,
                    node_key=node_key,
                    error=exc,
                )
                continue
            await self.emit(
                ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED,
                session_id,
                request,
                invocation,
                node_key=node_key,
            )
            return result

    async def _revise(
        self,
        session: RuntimeSession,
        request: DecisionRequest,
        gate: Gate | None,
        human_decision: GateDecisionInput | None,
    ) -> PlanDelta:
        current = self._session_state.plan_from_session(session)
        feedback = (
            feedback_for_replan(
                gate,
                dict(human_decision.payload) if human_decision is not None else {},
            )
            if gate is not None
            else ()
        )
        return await self._planner.revise_plan(
            current.goal,
            current,
            feedback,
            node_facts=returned_node_facts(session),
            decision=request,
        )

    def _decision(
        self,
        session: RuntimeSession,
        request: DecisionRequest,
        delta: PlanDelta,
        gate: Gate | None,
        human_decision: GateDecisionInput | None,
    ) -> OrchestratorDecision:
        revision = None
        if delta.has_changes:
            current = self._session_state.plan_from_session(session)
            try:
                # Candidate admission refuses with typed errors only (ADR-0014 D4:
                # refused, round consumed); any other error is a defect.
                updated = current.apply_delta(delta)
                self._validate_candidate(updated)
            except (
                PlannerOutputError,
                WorkflowAdmissionError,
                UnexecutedProtocolError,
            ) as exc:
                raise OrchestratorDecisionRefusedError(str(exc)) from exc
            revision = updated.to_goal_workflow_proposal()
        complete = None
        if delta.complete:
            try:
                complete = OrchestratorAgent.session_completion_proposal(session)
            except SessionCompletionRefusedError as exc:
                raise OrchestratorDecisionRefusedError(str(exc)) from exc
        return OrchestratorDecision(
            round=request.round,
            trigger=request.trigger,
            expected_base_digest=session.workflow_digest,
            delta_digest=canonical_contract_digest(
                delta.model_dump(mode="json", exclude={"metadata"})
            ),
            revision=revision,
            complete=complete,
            gate_id=gate.id if gate is not None else None,
            resolution=delta.resolution,
            accepted_checks=delta.accepted_checks,
            human_decision=human_decision,
            reason=delta.rationale,
            feedback_refs=delta.feedback_refs,
        )

    async def emit(
        self,
        kind: ObservationEventKind,
        session_id: str,
        request: DecisionRequest,
        invocation: object,
        *,
        node_key: str | None = None,
        error: BaseException | None = None,
    ) -> None:
        """One countable event per orchestrator plan/revise episode."""

        if self._emitter is None:
            return
        operation = (
            "initial_plan"
            if request.trigger is OrchestratorDecisionTrigger.INITIAL
            else "revise_plan"
        )
        detail: dict[str, object] = {"role": ORCHESTRATOR_ROLE}
        if isinstance(invocation, dict):
            detail.update(invocation)
        detail.update(
            operation=operation,
            trigger=request.trigger.value,
            round=request.round,
        )
        if error is not None:
            detail.update(error=str(error), error_type=type(error).__name__)
        await self._emitter.emit(
            ObservationEvent(
                kind=kind,
                session_id=session_id,
                node_key=node_key,
                actor=ORCHESTRATOR_ROLE,
                source="orchestration",
                level="error" if error is not None else "info",
                detail=detail,
            )
        )


def _failed(session: RuntimeSession, node_key: str | None) -> RuntimeDecision:
    node = session.nodes.get(node_key) if node_key is not None else None
    return RuntimeDecision(
        kind=RuntimeDecisionKind.FAIL,
        session_id=session.id,
        node_key=node.key if node is not None else "",
        node_status=node.status if node is not None else NodeStatus.QUEUED,
        error=session.error_message,
    )


__all__ = ["GoalDecisionRuntime", "decision_trigger"]
