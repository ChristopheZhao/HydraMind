"""Shared explicit assembly for goal-capable control tests."""

from __future__ import annotations

from hydramind.control import (
    EffectiveExecutionProfile,
    InMemorySessionStore,
    SessionService,
    SessionStore,
)
from hydramind.observability import Emitter
from hydramind.orchestration.planning_contracts import (
    validate_goal_workflow_proposal,
)
from hydramind.orchestration.prompts import PromptLibrary


def goal_execution_profile() -> EffectiveExecutionProfile:
    return EffectiveExecutionProfile(
        external_prompt_identity=PromptLibrary().canonical_identity(),
        enable_episodic_memory=False,
        enable_agent_memory=False,
        memory_store_kind=None,
        memory_store_path=None,
        max_tool_rounds=4,
        max_auto_repairs=1,
    )


def goal_session_service(
    store: SessionStore | None = None,
    *,
    emitter: Emitter | None = None,
) -> SessionService:
    return SessionService(
        store or InMemorySessionStore(),
        emitter=emitter,
        goal_workflow_admission=validate_goal_workflow_proposal,
    )


__all__ = ["goal_execution_profile", "goal_session_service"]
