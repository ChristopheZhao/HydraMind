"""Goal repair runtime adapter."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from hydramind.control import (
    ControlPlane,
    DecisionAction,
    Gate,
    GateDecisionInput,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
)
from hydramind.orchestration.goal_repair import (
    ReplanNodeFacts,
    feedback_for_replan,
    gate_has_failed_verifiers,
    node_facts_for_replan,
)
from hydramind.orchestration.planning import PlanDelta


class SessionResumer(Protocol):
    """Minimal session-resume surface needed by repair runtime."""

    async def resume_session(
        self,
        session_id: str,
        decision: GateDecisionInput,
    ) -> RuntimeDecision: ...


class PlanRevisionFn(Protocol):
    """Session-scope orchestrator revision entry point."""

    def __call__(
        self,
        session_id: str,
        feedback: tuple[str, ...],
        /,
        *,
        node_facts: ReplanNodeFacts | None = None,
    ) -> Awaitable[PlanDelta]: ...


AgentForSessionFn = Callable[[str], Awaitable[SessionResumer]]


class GoalRepairRuntime:
    """Owns goal repair-loop mechanics without deciding plan content."""

    def __init__(
        self,
        *,
        control: ControlPlane,
        revise_goal_session: PlanRevisionFn,
        agent_for_session: AgentForSessionFn,
        max_repair_attempts: int = 1,
    ) -> None:
        self._control = control
        self._revise_goal_session = revise_goal_session
        self._agent_for_session = agent_for_session
        self._max_repair_attempts = max(0, max_repair_attempts)

    async def prepare_gate_decision(
        self,
        session_id: str,
        decision: GateDecisionInput,
    ) -> GateDecisionInput:
        if decision.action is not DecisionAction.REPLAN:
            return decision
        session = await self._control.service.get_session(session_id)
        gate = _gate_for_decision(session, decision)
        feedback = feedback_for_replan(gate, decision.payload)
        await self._revise_goal_session(
            session_id,
            feedback,
            node_facts=node_facts_for_replan(session, gate),
        )
        return decision

    async def maybe_auto_repair(
        self,
        session_id: str,
        decision: RuntimeDecision,
    ) -> RuntimeDecision:
        """Run bounded agent-driven verifier-failure repair."""

        while (
            self._max_repair_attempts > 0
            and decision.kind is RuntimeDecisionKind.AWAIT_GATE
        ):
            gate = decision.gate
            if gate is None or not gate_has_failed_verifiers(gate):
                return decision
            await self._agent_for_session(session_id)
            reserved = await self._control.service.reserve_auto_repair_attempt(
                session_id,
                max_attempts=self._max_repair_attempts,
            )
            if not reserved:
                return decision
            feedback = feedback_for_replan(gate, {})
            session = await self._control.service.get_session(session_id)
            delta = await self._revise_goal_session(
                session_id,
                feedback,
                node_facts=node_facts_for_replan(session, gate),
            )
            if not _delta_has_changes(delta):
                return decision
            repair = repair_decision_for_delta(gate, delta)
            agent = await self._agent_for_session(session_id)
            decision = await agent.resume_session(session_id, repair)
        return decision


def _gate_for_decision(session: RuntimeSession, decision: GateDecisionInput) -> Gate:
    for node in session.nodes.values():
        for gate in node.gates:
            if gate.id == decision.gate_id:
                return gate
    raise RuntimeError(f"gate {decision.gate_id!r} not found in session {session.id}")


def repair_decision_for_delta(
    gate: Gate,
    delta: PlanDelta,
) -> GateDecisionInput:
    """Build the gate decision that records an agent-applied repair."""

    return GateDecisionInput(
        gate_id=gate.id,
        action=DecisionAction.REPLAN,
        actor="orchestrator",
        rationale="agent-driven verifier feedback repair",
        payload={"feedback": list(delta.feedback_refs)},
    )


def _delta_has_changes(delta: PlanDelta) -> bool:
    return bool(delta.add_tasks or delta.update_tasks or delta.remove_task_keys)


__all__ = [
    "GoalRepairRuntime",
    "repair_decision_for_delta",
]
