"""Goal-driven orchestration entrypoint."""

from __future__ import annotations

from hydramind.control import (
    ControlPlane,
    EffectiveExecutionProfile,
    GateDecisionInput,
    RuntimeDecision,
    RuntimeSession,
)
from hydramind.harness import ModelProvider
from hydramind.observability import Emitter, ObservationEvent, ObservationEventKind
from hydramind.orchestration.agent import (
    ReportBuilder,
    StaticExecutionBindingError,
    ToolProvider,
    ToolRunner,
)
from hydramind.orchestration.goal_agent_factory import (
    GoalAgentFactory,
    GoalSessionAgent,
)
from hydramind.orchestration.goal_repair import ReplanNodeFacts
from hydramind.orchestration.goal_repair_runtime import GoalRepairRuntime
from hydramind.orchestration.goal_session_state import GoalSessionState
from hydramind.orchestration.memory_context import MemoryContextRetriever
from hydramind.orchestration.planning import (
    ORCHESTRATOR_INVOCATION_KEY,
    ORCHESTRATOR_ROLE,
    ExecutionPlan,
    GoalSpec,
    ModelGoalPlanner,
    PlanDelta,
    PlannerProvider,
)
from hydramind.orchestration.planning_contracts import admit_goal_plan
from hydramind.orchestration.prompts import PromptLibrary
from hydramind.orchestration.verification import VerifierRunner

__all__ = [
    "GoalDrivenOrchestratorAgent",
]


class GoalDrivenOrchestratorAgent:
    """Starts runtime sessions from goals instead of static workflow files."""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        control: ControlPlane,
        planner: PlannerProvider | None = None,
        prompts: PromptLibrary | None = None,
        tool_provider: ToolProvider | None = None,
        tool_runner: ToolRunner | None = None,
        report_builder: ReportBuilder | None = None,
        verifier_runner: VerifierRunner | None = None,
        max_repair_attempts: int = 1,
        emitter: Emitter | None = None,
        max_tool_rounds: int = 4,
        max_steps: int = 100,
        memory_retriever: MemoryContextRetriever | None = None,
        effective_execution_profile: EffectiveExecutionProfile | None = None,
    ) -> None:
        effective_prompts = prompts or PromptLibrary()
        effective_profile = effective_execution_profile or EffectiveExecutionProfile(
            external_prompt_identity=effective_prompts.canonical_identity(),
            enable_episodic_memory=False,
            enable_agent_memory=False,
            memory_store_kind=None,
            memory_store_path=None,
            max_tool_rounds=max_tool_rounds,
            max_auto_repairs=max_repair_attempts,
        )
        if effective_profile.external_prompt_identity != effective_prompts.canonical_identity():
            raise ValueError("goal effective profile does not match the prompt library")
        if effective_profile.max_tool_rounds != max_tool_rounds:
            raise ValueError("goal effective profile does not match max_tool_rounds")
        if effective_profile.max_auto_repairs != max_repair_attempts:
            raise ValueError("goal effective profile does not match max_repair_attempts")
        if (
            effective_profile.enable_episodic_memory is None
            or effective_profile.enable_agent_memory is None
        ):
            raise ValueError("goal effective profile requires resolved memory flags")
        self._provider = provider
        self._control = control
        self._emitter = emitter
        self._effective_execution_profile = effective_profile
        self._session_state = GoalSessionState(control)
        self._agent_factory = GoalAgentFactory(
            provider=provider,
            control=control,
            prompts=effective_prompts,
            tool_provider=tool_provider,
            tool_runner=tool_runner,
            report_builder=report_builder,
            verifier_runner=verifier_runner,
            emitter=emitter,
            max_tool_rounds=max_tool_rounds,
            max_steps=max_steps,
            memory_retriever=memory_retriever,
            effective_execution_profile=effective_profile,
        )
        self._planner = planner or ModelGoalPlanner(provider)
        self._agents: dict[tuple[str, str, str], GoalSessionAgent] = {}
        self._repair_runtime = GoalRepairRuntime(
            control=control,
            revise_goal_session=self.revise_goal_session,
            agent_for_session=self._agent_for_session,
            max_repair_attempts=max_repair_attempts,
        )

    async def start_goal(
        self,
        goal: GoalSpec,
        *,
        input_payload: dict[str, object] | None = None,
        metadata: dict[str, object] | None = None,
    ) -> RuntimeSession:
        planned = await self._planner.initial_plan(goal)
        invocation = planned.metadata.get(ORCHESTRATOR_INVOCATION_KEY)
        if invocation is not None:
            metadata = dict(planned.metadata)
            del metadata[ORCHESTRATOR_INVOCATION_KEY]
            planned = planned.model_copy(update={"metadata": metadata})
        plan = admit_goal_plan(planned, expected_goal=goal)
        agent = self._agent_factory.build(plan)
        payload: dict[str, object] = {"goal": goal.objective}
        if input_payload:
            payload.update(input_payload)
        session = await self._session_state.create_session(
            plan,
            input_payload=payload,
            metadata=metadata,
            effective_execution_profile=self._effective_execution_profile,
        )
        self._agents[self._cache_key(session)] = agent
        await self._emit_planning_completed(session.id, "initial_plan", invocation)
        return session

    async def run_goal_session(self, session_id: str) -> RuntimeDecision:
        agent = await self._agent_for_session(session_id)
        decision = await agent.run_session(session_id)
        return await self._repair_runtime.maybe_auto_repair(session_id, decision)

    async def run_session(
        self,
        session_id: str,
        *,
        execution_owner: str | None = None,
        lease_ttl_seconds: int = 300,
        lease_heartbeat_interval_seconds: float | None = None,
    ) -> RuntimeDecision:
        """Worker-compatible session runner for queued goal sessions."""

        agent = await self._agent_for_session(session_id)
        decision = await agent.run_session(
            session_id,
            execution_owner=execution_owner,
            lease_ttl_seconds=lease_ttl_seconds,
            lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
        )
        return await self._repair_runtime.maybe_auto_repair(session_id, decision)

    async def resume_goal_session(
        self,
        session_id: str,
        decision: GateDecisionInput,
    ) -> RuntimeDecision:
        decision = await self._repair_runtime.prepare_gate_decision(
            session_id,
            decision,
        )
        agent = await self._agent_for_session(session_id)
        return await agent.resume_session(session_id, decision)

    async def apply_plan_delta(
        self,
        session_id: str,
        delta: PlanDelta,
    ) -> ExecutionPlan:
        updated = await self._session_state.apply_plan_delta(
            session_id, delta,
            validate_candidate=self._agent_factory.validate_proof_producers,
        )
        self._drop_cached_agents(session_id)
        return updated

    async def revise_goal_session(
        self,
        session_id: str,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: ReplanNodeFacts | None = None,
    ) -> PlanDelta:
        await self._agent_for_session(session_id)
        current = await self._session_state.plan_for_session(session_id)
        delta = await self._planner.revise_plan(
            current.goal,
            current,
            feedback,
            node_facts=node_facts,
        )
        await self._emit_planning_completed(
            session_id,
            "revise_plan",
            delta.metadata.get(ORCHESTRATOR_INVOCATION_KEY),
            node_key=node_facts.node_key if node_facts is not None else None,
        )
        if delta.add_tasks or delta.update_tasks or delta.remove_task_keys:
            await self.apply_plan_delta(session_id, delta)
        return delta

    async def run_goal(
        self,
        goal: GoalSpec,
        *,
        input_payload: dict[str, object] | None = None,
        metadata: dict[str, object] | None = None,
    ) -> RuntimeSession:
        session = await self.start_goal(
            goal,
            input_payload=input_payload,
            metadata=metadata,
        )
        await self.run_goal_session(session.id)
        return await self._control.service.get_session(session.id)

    async def _agent_for_session(self, session_id: str) -> GoalSessionAgent:
        session = await self._control.service.get_session(session_id)
        plan = self._session_state.plan_from_session(session)
        admitted_profile = session.effective_execution_profile
        if admitted_profile is None:
            raise StaticExecutionBindingError(
                "goal execution binding missing: no admitted effective execution profile"
            )
        if (
            admitted_profile != self._effective_execution_profile
            or admitted_profile.canonical_identity
            != self._effective_execution_profile.canonical_identity
        ):
            raise StaticExecutionBindingError(
                "goal execution binding mismatch: current runtime profile differs from admission"
            )
        cache_key = self._cache_key(session)
        existing = self._agents.get(cache_key)
        if existing is not None:
            return existing
        agent = self._agent_factory.build(plan)
        self._drop_cached_agents(session_id)
        self._agents[cache_key] = agent
        return agent

    async def _emit_planning_completed(
        self,
        session_id: str,
        operation: str,
        invocation: object,
        *,
        node_key: str | None = None,
    ) -> None:
        """One countable event per session-scope orchestrator plan/revise call."""

        if self._emitter is None:
            return
        detail: dict[str, object] = {"role": ORCHESTRATOR_ROLE, "operation": operation}
        if isinstance(invocation, dict):
            detail.update(invocation)
            detail["operation"] = operation
        await self._emitter.emit(
            ObservationEvent(
                kind=ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED,
                session_id=session_id,
                node_key=node_key,
                actor=ORCHESTRATOR_ROLE,
                source="orchestration",
                detail=detail,
            )
        )

    @staticmethod
    def _cache_key(session: RuntimeSession) -> tuple[str, str, str]:
        profile = session.effective_execution_profile
        if profile is None:
            raise StaticExecutionBindingError(
                "goal execution binding missing: no admitted effective execution profile"
            )
        return (session.id, session.workflow_digest, profile.canonical_identity)

    def _drop_cached_agents(self, session_id: str) -> None:
        stale = [key for key in self._agents if key[0] == session_id]
        for key in stale:
            self._agents.pop(key, None)
