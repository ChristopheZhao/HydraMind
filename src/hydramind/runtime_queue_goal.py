"""Queued goal-session runtime reconstruction helpers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from hydramind.control import (
    EffectiveExecutionProfile,
    RuntimeDecision,
    RuntimeSession,
    SessionService,
    SessionStore,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.harness import ModelProvider
from hydramind.orchestration import (
    GoalSpec,
    PromptLibrary,
    StaticExecutionBindingError,
)
from hydramind.orchestration.agent import ExecutionHarnessFactory
from hydramind.runtime_support import create_session_store, load_env_file


class GoalAgent(Protocol):
    async def start_goal(
        self,
        goal: GoalSpec,
        *,
        input_payload: dict[str, Any] | None = None,
        metadata: dict[str, object] | None = None,
    ) -> RuntimeSession: ...

    async def run_session(
        self,
        session_id: str,
        *,
        execution_owner: str | None = None,
        lease_ttl_seconds: int = 300,
        lease_heartbeat_interval_seconds: float | None = None,
    ) -> RuntimeDecision: ...


class GoalRuntimeBundle(Protocol):
    @property
    def agent(self) -> GoalAgent: ...


GoalRuntimeBundleBuilder = Callable[..., GoalRuntimeBundle]


def build_goal_session_orchestrator(
    *,
    build_goal_runtime_bundle: GoalRuntimeBundleBuilder,
    provider: ModelProvider | None,
    provider_name: str | None,
    env_file: str | Path | None,
    live_tools: bool,
    session_store: SessionStore | None,
    session_store_kind: str,
    store_path: str | Path | None,
    emitter: Any | None,
    planner_name: str,
    execution_harness_factory: ExecutionHarnessFactory | None = None,
    artifact_root: str | Path | None,
    approved_tools: tuple[str, ...],
    allowed_process_commands: tuple[str, ...],
    allowed_process_argv_prefixes: tuple[tuple[str, ...], ...],
    enable_episodic_memory: bool | None,
    enable_agent_memory: bool | None,
    memory_store_kind: str | None,
    memory_store_path: str | Path | None,
    max_tool_rounds: int | None,
    max_steps: int | None = None,
    max_concurrency: int | None = None,
    prompts: PromptLibrary | None = None,
    max_decision_rounds: int | None,
    decision_rounds_threshold: int | None,
) -> QueuedGoalSessionOrchestrator:
    if env_file is not None:
        load_env_file(env_file)
    store = session_store or create_session_store(session_store_kind, store_path)
    return QueuedGoalSessionOrchestrator(
        build_goal_runtime_bundle=build_goal_runtime_bundle,
        session_store=store,
        provider=provider,
        provider_name=provider_name,
        live_tools=live_tools,
        session_store_kind=session_store_kind,
        store_path=store_path,
        emitter=emitter,
        planner_name=planner_name,
        execution_harness_factory=execution_harness_factory,
        artifact_root=artifact_root,
        approved_tools=approved_tools,
        allowed_process_commands=allowed_process_commands,
        allowed_process_argv_prefixes=allowed_process_argv_prefixes,
        enable_episodic_memory=enable_episodic_memory,
        enable_agent_memory=enable_agent_memory,
        memory_store_kind=memory_store_kind,
        memory_store_path=memory_store_path,
        max_tool_rounds=max_tool_rounds,
        max_steps=max_steps,
        max_concurrency=max_concurrency,
        prompts=prompts,
        max_decision_rounds=max_decision_rounds,
        decision_rounds_threshold=decision_rounds_threshold,
    )


class QueuedGoalSessionOrchestrator:
    def __init__(
        self,
        *,
        build_goal_runtime_bundle: GoalRuntimeBundleBuilder,
        session_store: SessionStore,
        provider: ModelProvider | None,
        provider_name: str | None,
        live_tools: bool,
        session_store_kind: str,
        store_path: str | Path | None,
        emitter: Any | None,
        planner_name: str,
        execution_harness_factory: ExecutionHarnessFactory | None = None,
        artifact_root: str | Path | None,
        approved_tools: tuple[str, ...],
        allowed_process_commands: tuple[str, ...],
        allowed_process_argv_prefixes: tuple[tuple[str, ...], ...],
        enable_episodic_memory: bool | None,
        enable_agent_memory: bool | None,
        memory_store_kind: str | None,
        memory_store_path: str | Path | None,
        max_tool_rounds: int | None,
        max_steps: int | None = None,
        max_concurrency: int | None = None,
        prompts: PromptLibrary | None = None,
        max_decision_rounds: int | None,
        decision_rounds_threshold: int | None,
    ) -> None:
        self._build_goal_runtime_bundle = build_goal_runtime_bundle
        self._session_store = session_store
        self._provider = provider
        self._provider_name = provider_name
        self._live_tools = live_tools
        self._session_store_kind = session_store_kind
        self._store_path = store_path
        self._emitter = emitter
        self._planner_name = planner_name
        self._execution_harness_factory = execution_harness_factory
        self._artifact_root = artifact_root
        self._approved_tools = approved_tools
        self._allowed_process_commands = allowed_process_commands
        self._allowed_process_argv_prefixes = allowed_process_argv_prefixes
        self._enable_episodic_memory = enable_episodic_memory
        self._enable_agent_memory = enable_agent_memory
        self._memory_store_kind = memory_store_kind
        self._memory_store_path = memory_store_path
        self._max_tool_rounds = max_tool_rounds
        self._max_steps = max_steps
        self._max_concurrency = max_concurrency
        self._prompts = prompts
        self._max_decision_rounds = max_decision_rounds
        self._decision_rounds_threshold = decision_rounds_threshold

    async def run_session(
        self,
        session_id: str,
        *,
        execution_owner: str | None = None,
        lease_ttl_seconds: int = 300,
        lease_heartbeat_interval_seconds: float | None = None,
    ) -> RuntimeDecision:
        session = await SessionService(self._session_store).get_session(session_id)
        expected_prompts = self._prompts or PromptLibrary()
        admitted = _admitted_goal_profile(session, expected_prompts=expected_prompts)
        _require_worker_match(
            "enable_episodic_memory",
            self._enable_episodic_memory,
            admitted.enable_episodic_memory,
        )
        _require_worker_match(
            "enable_agent_memory",
            self._enable_agent_memory,
            admitted.enable_agent_memory,
        )
        _require_worker_match(
            "memory_store_kind",
            self._memory_store_kind,
            admitted.memory_store_kind,
        )
        supplied_memory_path = (
            str(Path(self._memory_store_path))
            if self._memory_store_path is not None
            else None
        )
        _require_worker_match(
            "memory_store_path",
            supplied_memory_path,
            admitted.memory_store_path,
        )
        _require_worker_match(
            "max_tool_rounds",
            self._max_tool_rounds,
            admitted.max_tool_rounds,
        )
        _require_worker_match(
            "max_steps",
            self._max_steps,
            admitted.max_steps,
        )
        _require_worker_match(
            "max_concurrency",
            self._max_concurrency,
            admitted.max_concurrency,
        )
        _require_worker_match(
            "max_decision_rounds",
            self._max_decision_rounds,
            admitted.max_decision_rounds,
        )
        _require_worker_match(
            "decision_rounds_threshold",
            self._decision_rounds_threshold,
            admitted.decision_rounds_threshold,
        )
        bundle = self._build_goal_runtime_bundle(
            provider=self._provider,
            provider_name=self._provider_name,
            env_file=None,
            live_tools=self._live_tools,
            session_store=self._session_store,
            session_store_kind=self._session_store_kind,
            store_path=self._store_path,
            emitter=self._emitter,
            planner_name=self._planner_name,
            execution_harness_factory=self._execution_harness_factory,
            artifact_root=self._artifact_root,
            approved_tools=self._approved_tools,
            allowed_process_commands=self._allowed_process_commands,
            allowed_process_argv_prefixes=self._allowed_process_argv_prefixes,
            enable_episodic_memory=admitted.enable_episodic_memory,
            enable_agent_memory=admitted.enable_agent_memory,
            memory_store_kind=admitted.memory_store_kind,
            memory_store_path=(
                Path(admitted.memory_store_path)
                if admitted.memory_store_path is not None
                else None
            ),
            prompts=expected_prompts,
            max_tool_rounds=admitted.max_tool_rounds,
            max_steps=admitted.max_steps,
            max_concurrency=admitted.max_concurrency,
            max_decision_rounds=admitted.max_decision_rounds,
            decision_rounds_threshold=admitted.decision_rounds_threshold,
        )
        return await bundle.agent.run_session(
            session_id,
            execution_owner=execution_owner,
            lease_ttl_seconds=lease_ttl_seconds,
            lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
        )


class GoalExecutionBindingError(StaticExecutionBindingError):
    """Queued goal worker input does not match the admitted execution profile."""


def _admitted_goal_profile(
    session: RuntimeSession,
    *,
    expected_prompts: PromptLibrary,
) -> EffectiveExecutionProfile:
    if workflow_blueprint_digest(session.workflow_blueprint) != session.workflow_digest:
        raise GoalExecutionBindingError(
            "goal execution binding mismatch: persisted workflow digest is invalid"
        )
    profile = session.effective_execution_profile
    if profile is None:
        raise GoalExecutionBindingError(
            "goal execution binding missing: no admitted effective execution profile"
        )
    if (
        profile.enable_episodic_memory is None
        or profile.enable_agent_memory is None
        or profile.max_tool_rounds is None
        or profile.max_decision_rounds is None
        or profile.decision_rounds_threshold is None
    ):
        raise GoalExecutionBindingError(
            "goal execution binding incomplete: required resolved values are missing"
        )
    if profile.external_prompt_identity != expected_prompts.canonical_identity():
        raise GoalExecutionBindingError(
            "goal execution binding mismatch: current prompt identity differs from admission"
        )
    return profile


def _require_worker_match(name: str, supplied: Any, admitted: Any) -> None:
    if supplied is not None and supplied != admitted:
        raise GoalExecutionBindingError(
            f"goal execution binding mismatch: worker {name} differs from admission"
        )


__all__ = [
    "GoalExecutionBindingError",
    "GoalRuntimeBundleBuilder",
    "QueuedGoalSessionOrchestrator",
    "build_goal_session_orchestrator",
]
