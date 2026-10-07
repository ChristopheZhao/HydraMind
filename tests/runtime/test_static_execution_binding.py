"""Static queued execution-profile binding regressions."""

from __future__ import annotations

from pathlib import Path

import pytest

from hydramind.control import BUILTIN_NO_GATE_POLICY, SessionService, SqliteSessionStore
from hydramind.control.states import SessionOrchestration
from hydramind.runtime import (
    create_queued_session,
    load_workflow_blueprint,
    run_queued_session_once,
)
from hydramind.runtime_worker import WorkerDeliveryAction
from hydramind.testing import MockProvider, ScriptedTurn


def _write_workflow(path: Path) -> None:
    policy = BUILTIN_NO_GATE_POLICY
    path.write_text(
        f"""
name: static-binding
nodes:
  - key: work
    role: writer
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_static_queued_resume_accepts_exact_admitted_binding(
    tmp_path: Path,
) -> None:
    workflow = tmp_path / "workflow.yaml"
    store_path = tmp_path / "sessions.sqlite"
    _write_workflow(workflow)
    session = await create_queued_session(
        workflow,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    profile = session.effective_execution_profile
    assert profile is not None
    assert profile.external_prompt_identity.startswith("sha256:")

    provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    result = await run_queued_session_once(
        workflow,
        session_id=session.id,
        provider=provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )

    assert result.status == "completed"
    assert len(provider.invocations) == 1


@pytest.mark.asyncio
async def test_static_queued_resume_rejects_missing_profile_without_pollution(
    tmp_path: Path,
) -> None:
    workflow = tmp_path / "workflow.yaml"
    store_path = tmp_path / "sessions.sqlite"
    _write_workflow(workflow)
    store = SqliteSessionStore(store_path)
    session = await SessionService(store).create_session(
        load_workflow_blueprint(workflow),
        orchestration=SessionOrchestration.DECLARED,
    )
    before = await store.get(session.id)
    assert before is not None
    assert before.effective_execution_profile is None
    provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])

    result = await run_queued_session_once(
        workflow,
        session_id=session.id,
        provider=provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    after = await store.get(session.id)

    assert result.status == "error"
    assert result.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert result.error_type == "StaticExecutionBindingError"
    assert "binding missing" in (result.error or "")
    assert provider.invocations == []
    assert after == before
