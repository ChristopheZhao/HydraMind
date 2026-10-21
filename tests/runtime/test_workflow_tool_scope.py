from __future__ import annotations

import pytest

from hydramind.control import BUILTIN_NO_GATE_POLICY, InMemorySessionStore
from hydramind.control.states import NodeStatus, SessionStatus
from hydramind.harness import StopReason, ToolCall
from hydramind.runtime import (
    build_runtime_bundle,
    load_workflow_blueprint,
    run_workflow_file,
)
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolError


def _no_gate_policy_yaml() -> str:
    policy = BUILTIN_NO_GATE_POLICY
    return "\n".join(
        (
            f"      mode: {policy.mode.value}",
            f"      profile_ref: {policy.profile_ref}",
            f'      profile_version: "{policy.profile_version}"',
            f"      profile_digest: {policy.profile_digest}",
        )
    )


def test_load_workflow_blueprint_normalizes_node_tools(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: scoped_tools
nodes:
  - key: write
    role: writer
    tools: [artifact.write_text, artifact.write_text, " time.now "]
  - key: review
    role: reviewer
    config:
      tools: [search.web]
    requires: [write]
  - key: summarize
    role: writer
    requires: [review]
""",
        encoding="utf-8",
    )

    blueprint = load_workflow_blueprint(workflow)

    assert blueprint.nodes[0].config["tools"] == [
        "artifact.write_text",
        "time.now",
    ]
    assert blueprint.nodes[1].config["tools"] == ["search.web"]
    assert "tools" not in blueprint.nodes[2].config


def test_load_workflow_blueprint_rejects_scalar_node_tools(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: invalid_tools
nodes:
  - key: write
    role: writer
    tools: artifact.write_text
""",
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="must be a list of tool names"):
        load_workflow_blueprint(workflow)


def test_load_workflow_blueprint_rejects_non_string_dependency(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: invalid_dependency
nodes:
  - key: write
    role: writer
    requires: [123]
""",
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="must be a tool name string"):
        load_workflow_blueprint(workflow)


def test_load_workflow_blueprint_rejects_false_requires(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: invalid_requires
nodes:
  - key: write
    role: writer
    requires: false
""",
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="requires must be a list"):
        load_workflow_blueprint(workflow)


def test_load_workflow_blueprint_rejects_list_config(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: invalid_config
nodes:
  - key: write
    role: writer
    config: []
""",
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="config must be a mapping"):
        load_workflow_blueprint(workflow)


def test_load_workflow_blueprint_rejects_reserved_tools_shadow(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: invalid_shadow
nodes:
  - key: write
    role: writer
    tools: [artifact.write_text]
    config:
      tools: [search.web]
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="both typed and config"):
        load_workflow_blueprint(workflow)


@pytest.mark.asyncio
async def test_workflow_runtime_exposes_no_tools_without_node_declaration(
    tmp_path,
) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: no_tools
nodes:
  - key: work
    role: writer
    gate_policy:
{_no_gate_policy_yaml()}
""",
        encoding="utf-8",
    )
    backend = MockProvider(scripted=[ScriptedTurn(content='{"ok": true}')])

    session = await run_workflow_file(workflow, provider=backend, env_file=None)

    assert session.status is SessionStatus.COMPLETED
    assert backend.invocations[0]["tools"] == []


@pytest.mark.asyncio
async def test_workflow_runtime_exposes_only_declared_node_tools(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: scoped_tools
nodes:
  - key: write
    role: writer
    gate_policy:
{_no_gate_policy_yaml()}
    tools: [artifact.write_text]
  - key: review
    role: reviewer
    requires: [write]
    gate_policy:
{_no_gate_policy_yaml()}
""",
        encoding="utf-8",
    )
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "write/out.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
            ScriptedTurn(content='{"reviewed": true}'),
        ]
    )

    session = await run_workflow_file(workflow, provider=backend, env_file=None)

    assert session.status is SessionStatus.COMPLETED
    assert [tool.name for tool in backend.invocations[0]["tools"]] == [
        "artifact.write_text"
    ]
    assert [tool.name for tool in backend.invocations[1]["tools"]] == [
        "artifact.write_text"
    ]
    assert backend.invocations[2]["tools"] == []
    assert (tmp_path / "artifacts" / "write" / "out.txt").exists()


def test_workflow_runtime_rejects_unknown_declared_tool(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: missing_tools
nodes:
  - key: work
    role: writer
    gate_policy:
{_no_gate_policy_yaml()}
    tools: [missing.tool]
""",
        encoding="utf-8",
    )

    with pytest.raises((ValueError, ToolError), match=r"missing\.tool"):
        build_runtime_bundle(workflow, provider=MockProvider(), env_file=None)


@pytest.mark.asyncio
async def test_workflow_undeclared_tool_call_does_not_execute(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: blocked_tool
nodes:
  - key: work
    role: writer
    gate_policy:
{_no_gate_policy_yaml()}
""",
        encoding="utf-8",
    )
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={
                            "path": "blocked/out.txt",
                            "content": "should not write",
                        },
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"should_not_run": true}'),
        ]
    )

    store = InMemorySessionStore()
    # ADR-0015 D6: the unresolved call raises and aborts the execution; it is
    # not rewritten into a FAILED session.
    with pytest.raises(RuntimeError, match=r"unresolved tool calls: artifact\.write_text"):
        await run_workflow_file(workflow, provider=backend, env_file=None, session_store=store)
    (session_id,) = await store.all_ids()
    session = await store.get(session_id)
    assert session is not None

    assert session.status is SessionStatus.RUNNING
    assert session.nodes["work"].status is NodeStatus.QUEUED
    assert backend.invocations[0]["tools"] == []
    assert len(backend.invocations) == 1
    attempt = session.nodes["work"].latest_attempt()
    assert attempt is not None
    assert attempt.tool_executions == []
    assert not (tmp_path / "artifacts" / "blocked" / "out.txt").exists()
