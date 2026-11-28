"""Goal-driven orchestration entrypoint."""

from __future__ import annotations

from hydramind.control import (
    ControlPlane,
    EffectiveExecutionProfile,
    OrchestratorDecisionTrigger,
    RuntimeDecision,
    RuntimeSession,
    SessionOrchestration,
)
from hydramind.control.workflow_contract import validate_quality_proof_capability
from hydramind.harness import ModelProvider
from hydramind.observability import Emitter, ObservationEventKind
from hydramind.orchestration.agent import (
    ExecutionHarnessFactory,
    ReportBuilder,
    StaticExecutionBindingError,
    ToolProvider,
    ToolRunner,
)
from hydramind.orchestration.goal_agent_factory import (
    GoalAgentFactory,
    GoalSessionAgent,
)
from hydramind.orchestration.goal_repair import DecisionRequest
from hydramind.orchestration.goal_repair_runtime import GoalDecisionRuntime
from hydramind.orchestration.goal_session_state import GoalSessionState
from hydramind.orchestration.memory_context import MemoryContextRetriever
from hydramind.orchestration.planning import (
    ORCHESTRATOR_INVOCATION_KEY,
    GoalSpec,
    ModelGoalPlanner,
    PlannerProvider,
)
from hydramind.orchestration.planning_contracts import (
    PlannerOutputError,
    admit_goal_plan,
)
from hydramind.orchestration.prompts import PromptLibrary
from hydramind.orchestration.verification import VerifierRunner

__all__ = [
    "GoalDrivenOrchestratorAgent",
]


class GoalDrivenOrchestratorAgent:
    """Starts autonomous runtime sessions from goals instead of static workflow files."""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        control: ControlPlane,
        planner: PlannerProvider | None = None,
        execution_harness_factory: ExecutionHarnessFactory | None = None,
        prompts: PromptLibrary | None = None,
        tool_provider: ToolProvider | None = None,
        tool_runner: ToolRunner | None = None,
        report_builder: ReportBuilder | None = None,
        verifier_runner: VerifierRunner | None = None,
        max_decision_rounds: int | None = None,
        decision_rounds_threshold: int | None = None,
        emitter: Emitter | None = None,
        max_tool_rounds: int = 4,
        max_steps: int | None = None,
        max_concurrency: int | None = None,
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
            max_steps=max_steps,
            max_concurrency=max_concurrency,
            max_decision_rounds=max_decision_rounds,
            decision_rounds_threshold=decision_rounds_threshold,
        )
        if effective_profile.external_prompt_identity != effective_prompts.canonical_identity():
            raise ValueError("goal effective profile does not match the prompt library")
        if effective_profile.max_tool_rounds != max_tool_rounds:
            raise ValueError("goal effective profile does not match max_tool_rounds")
        if max_steps is not None and effective_profile.max_steps != max_steps:
            raise ValueError("goal effective profile does not match max_steps")
        if max_concurrency is not None and effective_profile.max_concurrency != max_concurrency:
            raise ValueError("goal effective profile does not match max_concurrency")
        if max_decision_rounds is not None and (
            effective_profile.max_decision_rounds != max_decision_rounds
            or effective_profile.decision_rounds_threshold != decision_rounds_threshold
        ):
            raise ValueError("goal effective profile does not match the decision budget")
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
            execution_harness_factory=execution_harness_factory,
            provider=provider,
            control=control,
            prompts=effective_prompts,
            tool_provider=tool_provider,
            tool_runner=tool_runner,
            report_builder=report_builder,
            verifier_runner=verifier_runner,
            emitter=emitter,
            max_tool_rounds=max_tool_rounds,
            max_steps=effective_profile.max_steps,
            max_concurrency=effective_profile.max_concurrency,
            memory_retriever=memory_retriever,
            effective_execution_profile=effective_profile,
        )
        self._planner = planner or ModelGoalPlanner(
            provider, execution_harness_factory=execution_harness_factory, emitter=emitter,
            max_tool_rounds=max_tool_rounds, memory_retriever=memory_retriever,
        )
        self._agents: dict[tuple[str, str, str], GoalSessionAgent] = {}
        self._decisions = GoalDecisionRuntime(
            control=control,
            planner=self._planner,
            session_state=self._session_state,
            agent_for_session=self._agent_for_session,
            validate_candidate=self._agent_factory.validate_proof_producers,
            emitter=emitter,
        )

    async def start_goal(
        self,
        goal: GoalSpec,
        *,
        input_payload: dict[str, object] | None = None,
        metadata: dict[str, object] | None = None,
    ) -> RuntimeSession:
        from hydramind.orchestration.recipe_planning import validate_recipe_sources

        validate_recipe_sources(goal)
        if goal.quality_contract is not None:
            # A user declaration error is refused before any model call.
            validate_quality_proof_capability(goal.quality_contract)
        initial = DecisionRequest(
            trigger=OrchestratorDecisionTrigger.INITIAL,
            round=1,
            rounds_remaining=max(
                0, (self._effective_execution_profile.max_decision_rounds or 0) - 1
            ),
        )
        try:
            planned = await self._planner.initial_plan(goal)
        except PlannerOutputError as exc:
            # A refused initial plan writes nothing: no session exists yet. A
            # provider error is not a refusal and propagates without the event.
            await self._decisions.emit(
                ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED,
                "",
                initial,
                exc.invocation,
                error=exc,
            )
            raise
        invocation = planned.metadata.get(ORCHESTRATOR_INVOCATION_KEY)
        if invocation is not None:
            plan_metadata = dict(planned.metadata)
            del plan_metadata[ORCHESTRATOR_INVOCATION_KEY]
            planned = planned.model_copy(update={"metadata": plan_metadata})
        plan = admit_goal_plan(planned, expected_goal=goal)
        agent = self._agent_factory.build(plan)
        payload: dict[str, object] = {"goal": goal.objective}
        if input_payload:
            payload.update(input_payload)
        session = await self._session_state.create_session(
            plan,
            orchestration=SessionOrchestration.AUTONOMOUS,
            input_payload=payload,
            metadata=metadata,
            effective_execution_profile=self._effective_execution_profile,
        )
        self._agents[self._cache_key(session)] = agent
        await self._decisions.emit(
            ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED,
            session.id,
            initial,
            invocation,
        )
        return session

    async def run_goal_session(self, session_id: str) -> RuntimeDecision:
        return await self.run_session(session_id)

    async def run_session(
        self,
        session_id: str,
        *,
        execution_owner: str | None = None,
        lease_ttl_seconds: int = 300,
        lease_heartbeat_interval_seconds: float | None = None,
    ) -> RuntimeDecision:
        """Worker-compatible session runner for queued goal sessions."""

        return await self._decisions.run(
            session_id,
            execution_owner=execution_owner,
            lease_ttl_seconds=lease_ttl_seconds,
            lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
        )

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
