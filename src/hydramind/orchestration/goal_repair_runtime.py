"""Orchestrator decision loop for autonomous sessions (ADR-0014 M1).

Mechanism only: it invokes the orchestrator at the D5 triggers, reserves the
round first, and submits the orchestrator's typed output to Control. It never
chooses a resolution, a requeue or completion itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from hydramind.control import (
    ControlPlane,
    DecisionRefusedError,
    Gate,
    GateRoute,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionStatus,
)
from hydramind.control.gate_contracts import canonical_contract_digest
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
from hydramind.orchestration.planning_contracts import PlannerOutputError

# Only an explicit refusal of the orchestrator's output consumes a round and
# loops; every other exception, InvalidTransitionError included, is a defect
# and propagates (never swallowed).
_REFUSALS = (DecisionRefusedError,)

AgentForSessionFn = Callable[[str], Awaitable[GoalSessionAgent]]


def decision_trigger(decision: RuntimeDecision) -> OrchestratorDecisionTrigger | None:
    """Map one returned run decision to the D5 trigger it raises, if any."""

    if decision.kind is RuntimeDecisionKind.READY_SET_EMPTY:
        return OrchestratorDecisionTrigger.READY_SET_EMPTY
    if decision.kind is RuntimeDecisionKind.CONTINUE:
        return OrchestratorDecisionTrigger.BUDGET_NEAR
    if decision.kind is RuntimeDecisionKind.AWAIT_GATE:
        # Control's route row decides; Orchestration never recomputes it.
        if decision.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS:
            return OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
        if decision.gate_route is GateRoute.EXECUTION_FAILED_AUTONOMOUS:
            return OrchestratorDecisionTrigger.EXECUTION_FAILED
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

    async def decide(
        self,
        session_id: str,
        trigger: OrchestratorDecisionTrigger,
        *,
        gate: Gate | None = None,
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
                    if trigger
                    in {
                        OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
                        OrchestratorDecisionTrigger.EXECUTION_FAILED,
                    }
                    else None
                ),
            )
            invocation: object = None
            try:
                try:
                    delta = await self._revise(session, request, gate)
                except PlannerOutputError as exc:
                    invocation = exc.invocation
                    # Unparseable orchestrator output is a refused round; any
                    # other planning error is a defect and propagates.
                    raise DecisionRefusedError(str(exc)) from exc
                invocation = delta.metadata.get(ORCHESTRATOR_INVOCATION_KEY)
                decision = self._decision(session, request, delta, gate)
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
    ) -> PlanDelta:
        current = self._session_state.plan_from_session(session)
        feedback = feedback_for_replan(gate) if gate is not None else ()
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
                raise DecisionRefusedError(str(exc)) from exc
            revision = updated.to_goal_workflow_proposal()
        complete = None
        if delta.complete:
            try:
                complete = OrchestratorAgent.session_completion_proposal(
                    session, delta.result_nodes
                )
            except SessionCompletionRefusedError as exc:
                raise DecisionRefusedError(str(exc)) from exc
        return OrchestratorDecision(
            round=request.round,
            trigger=request.trigger,
            expected_base_digest=session.workflow_digest,
            delta_digest=canonical_contract_digest(
                delta.model_dump(mode="json", exclude={"metadata"})
            ),
            revision=revision,
            cancel_recipe_instances=delta.cancel_recipe_instances,
            complete=complete,
            gate_id=gate.id if gate is not None else None,
            resolution=delta.resolution,
            accepted_checks=delta.accepted_checks,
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
        trace_id = detail.get("trace_id")
        if error is not None:
            detail.update(error=str(error), error_type=type(error).__name__)
        await self._emitter.emit(
            ObservationEvent(
                kind=kind,
                session_id=session_id,
                node_key=node_key,
                trace_id=trace_id if isinstance(trace_id, str) else None,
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
