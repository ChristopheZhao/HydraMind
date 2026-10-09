"""Typed effective-execution-profile persistence contract."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from hydramind.control import (
    EffectiveExecutionProfile,
    RuntimeSession,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration


def _profile(
    *,
    prompt_hex: str = "a",
    max_tool_rounds: int | None = None,
) -> EffectiveExecutionProfile:
    return EffectiveExecutionProfile(
        external_prompt_identity=f"sha256:{prompt_hex * 64}",
        max_tool_rounds=max_tool_rounds,
    )


def _blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="profile-round-trip",
        nodes=(WorkflowNodeSpec(key="work", role="writer"),),
    )


def test_effective_execution_profile_is_immutable_with_derived_identity() -> None:
    profile = _profile(max_tool_rounds=4)
    same = _profile(max_tool_rounds=4)
    changed = _profile(max_tool_rounds=8)

    assert profile.canonical_identity == same.canonical_identity
    assert profile.canonical_identity != changed.canonical_identity
    assert "canonical_identity" not in profile.model_dump(mode="json")
    assert "effective_execution_profile" in RuntimeSession.model_fields
    assert "effective_execution_profile_digest" not in RuntimeSession.model_fields
    with pytest.raises(ValidationError, match="frozen"):
        profile.max_tool_rounds = 8


@pytest.mark.asyncio
async def test_profile_survives_runtime_session_json_and_sqlite_round_trip(
    tmp_path: Path,
) -> None:
    profile = _profile(prompt_hex="b", max_tool_rounds=4)
    db_path = tmp_path / "profile.sqlite"
    service = SessionService(SqliteSessionStore(db_path))

    created = await service.create_session(
        _blueprint(),
        effective_execution_profile=profile,
        orchestration=SessionOrchestration.DECLARED,
    )
    from_json = RuntimeSession.model_validate_json(created.model_dump_json())
    reloaded = await SessionService(SqliteSessionStore(db_path)).get_session(created.id)

    assert created.effective_execution_profile == profile
    assert from_json.effective_execution_profile == profile
    assert reloaded.effective_execution_profile == profile
    assert reloaded.effective_execution_profile is not None
    assert reloaded.effective_execution_profile.canonical_identity == (
        profile.canonical_identity
    )
