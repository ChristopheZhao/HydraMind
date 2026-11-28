"""P2 top-level Python SDK and CLI goal --recipe / --prompts tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import hydramind
from hydramind.cli import main as cli_main
from hydramind.control import BUILTIN_NO_GATE_POLICY, SessionStatus, SqliteSessionStore
from hydramind.testing import MockProvider, ScriptedTurn


def test_top_level_sdk_exports_production_api_and_excludes_testing() -> None:
    expected = {
        "AgentSpec",
        "EffectiveExecutionProfile",
        "Emitter",
        "ExecutionBudgetExhaustedError",
        "GoalArtifactQualityContract",
        "GoalSpec",
        "JsonlObserver",
        "ListObserver",
        "ModelProvider",
        "NodeStatus",
        "PromptLibrary",
        "PromptTemplate",
        "RuntimeSession",
        "SessionOrchestration",
        "SessionStatus",
        "StreamChunk",
        "TaskContract",
        "WorkflowBlueprint",
        "WorkflowNodeSpec",
        "__version__",
        "build_goal_runtime_bundle",
        "build_runtime_bundle",
        "create_model_provider_from_env",
        "load_workflow_blueprint",
        "run_goal",
        "run_workflow_file",
    }
    assert set(hydramind.__all__) == expected
    assert "MockProvider" not in hydramind.__all__
    assert not hasattr(hydramind, "MockProvider")


@pytest.mark.asyncio
async def test_top_level_sdk_run_workflow_file_works_end_to_end(tmp_path: Path) -> None:
    wf = tmp_path / "sdk.yaml"
    policy = BUILTIN_NO_GATE_POLICY
    wf.write_text(
        f"""
name: sdk-demo
max_steps: 2
nodes:
  - key: step1
    role: executor
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )
    session = await hydramind.run_workflow_file(
        wf,
        provider=MockProvider(scripted=[ScriptedTurn(content="sdk-ok")]),
        env_file=None,
    )
    assert session.status is SessionStatus.COMPLETED
    assert session.summary_output["step1"]["text"] == "sdk-ok"


def test_cli_goal_supports_recipe_and_prompts_with_strict_worker_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recipe_path = tmp_path / "recipe.yaml"
    prompts_path = tmp_path / "prompts.yaml"
    other_prompts_path = tmp_path / "other_prompts.yaml"
    store_path = tmp_path / "goal-cli.sqlite"
    policy = BUILTIN_NO_GATE_POLICY
    recipe_path.write_text(
        f"""
name: research_pair
nodes:
  - key: gather
    role: researcher
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
    config:
      tools: []
      execution_mode: subagent
""",
        encoding="utf-8",
    )
    prompts_path.write_text(
        """
researcher:
  system: "Custom researcher system prompt"
  user_template: "Input: {input}"
""",
        encoding="utf-8",
    )
    other_prompts_path.write_text(
        """
researcher:
  system: "Different researcher system prompt"
  user_template: "Input: {input}"
""",
        encoding="utf-8",
    )

    plan_json = json.dumps(
        {
            "recipe_instances": [
                {"recipe_name": "research_pair", "instance_id": "r1"}
            ],
            "tasks": [],
        }
    )
    complete_json = json.dumps(
        {
            "complete": True,
            "result_nodes": ["r1/gather"],
            "rationale": "recipe completed",
        }
    )

    created_provider = MockProvider(scripted=[ScriptedTurn(content=plan_json)])
    monkeypatch.setattr(
        "hydramind.runtime._create_provider",
        lambda _name: created_provider,
    )

    rc_enqueue = cli_main(
        [
            "goal",
            "Run the research recipe",
            "--provider",
            "mock",
            "--planner",
            "model",
            "--recipe",
            str(recipe_path),
            "--prompts",
            str(prompts_path),
            "--max-concurrency",
            "2",
            "--max-decision-rounds",
            "4",
            "--decision-rounds-threshold",
            "0",
            "--session-store",
            "sqlite",
            "--store-path",
            str(store_path),
            "--enqueue-only",
        ]
    )
    assert rc_enqueue == 0
    enqueued = json.loads(capsys.readouterr().out)
    session_id = enqueued["session_id"]
    assert enqueued["plan_tasks"] == ["r1/gather"]

    stored = SqliteSessionStore(store_path)
    import asyncio

    loaded = asyncio.run(stored.get(session_id))
    assert loaded is not None
    assert loaded.effective_execution_profile is not None
    assert loaded.effective_execution_profile.max_concurrency == 2
    assert (
        loaded.effective_execution_profile.external_prompt_identity
        == hydramind.PromptLibrary.from_yaml(prompts_path).canonical_identity()
    )

    # Worker with mismatched --prompts fails closed with GoalExecutionBindingError.
    worker_mismatch_provider = MockProvider()
    monkeypatch.setattr(
        "hydramind.runtime._create_provider",
        lambda _name: worker_mismatch_provider,
    )
    rc_bad = cli_main(
        [
            "worker",
            "goal-once",
            "--session-id",
            session_id,
            "--provider",
            "mock",
            "--planner",
            "model",
            "--prompts",
            str(other_prompts_path),
            "--session-store",
            "sqlite",
            "--store-path",
            str(store_path),
        ]
    )
    assert rc_bad == 1
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["error_type"] == "GoalExecutionBindingError"

    # Worker with matching --prompts completes cleanly.
    worker_provider = MockProvider(
        scripted=[
            ScriptedTurn(content="gathered findings"),
            ScriptedTurn(content=complete_json),
        ]
    )
    monkeypatch.setattr(
        "hydramind.runtime._create_provider",
        lambda _name: worker_provider,
    )
    rc_ok = cli_main(
        [
            "worker",
            "goal-once",
            "--session-id",
            session_id,
            "--provider",
            "mock",
            "--planner",
            "model",
            "--prompts",
            str(prompts_path),
            "--session-store",
            "sqlite",
            "--store-path",
            str(store_path),
        ]
    )
    assert rc_ok == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["status"] == "completed"
