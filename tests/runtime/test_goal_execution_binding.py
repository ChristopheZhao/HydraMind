"""Goal execution-profile admission and durable reconstruction tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydramind.control import RuntimeSession, SqliteSessionStore
from hydramind.orchestration import GoalSpec, PromptLibrary
from hydramind.runtime import create_queued_goal_session
from hydramind.testing import MockProvider, ScriptedTurn

pytestmark = pytest.mark.asyncio


async def test_goal_creation_round_trips_complete_resolved_profile(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "goal-sessions.sqlite"
    memory_path = tmp_path / "goal-memory.sqlite"
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                content='{"tasks":[{"key":"work","role":"writer","execution_mode":"direct"}]}'
            )
        ]
    )

    session = await create_queued_goal_session(
        GoalSpec(objective="Persist the admitted execution profile"),
        provider=provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=session_path,
        planner_name="model",
        enable_episodic_memory=True,
        enable_agent_memory=True,
        memory_store_kind="sqlite",
        memory_store_path=memory_path,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )

    profile = session.effective_execution_profile
    assert profile is not None
    assert profile.external_prompt_identity == PromptLibrary().canonical_identity()
    assert profile.enable_episodic_memory is True
    assert profile.enable_agent_memory is True
    assert profile.memory_store_kind == "sqlite"
    assert profile.memory_store_path == str(memory_path)
    assert profile.max_tool_rounds == 4
    assert profile.max_decision_rounds == 4
    assert profile.decision_rounds_threshold == 0
    assert profile.identity_version == "2"
    assert "runtime_overrides" not in session.metadata

    json_recovered = RuntimeSession.model_validate_json(session.model_dump_json())
    sqlite_recovered = await SqliteSessionStore(session_path).get(session.id)

    assert json_recovered.effective_execution_profile == profile
    assert sqlite_recovered is not None
    assert sqlite_recovered.effective_execution_profile == profile
    assert sqlite_recovered.model_dump(mode="json") == session.model_dump(mode="json")
