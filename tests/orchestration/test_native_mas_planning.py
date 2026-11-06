"""Native MAS specs through planning contracts."""

from __future__ import annotations

import json

import pytest

from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.mas import (
    AgentSpec,
    CollaborationProtocol,
    SharedWorkspace,
    TeamSpec,
)
from hydramind.orchestration import (
    ExecutionPlan,
    GoalSpec,
    ModelGoalPlanner,
    NodeExecutionMode,
    PlanTaskSpec,
)
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.testing import MockProvider, ScriptedTurn


def _team() -> TeamSpec:
    return TeamSpec(
        id="writing-team",
        tools=("artifact.write_text",),
        members=(
            AgentSpec(
                id="writer",
                role="writer",
                tools=("artifact.write_text",),
            ),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol=CollaborationProtocol(),
        workspace=SharedWorkspace(id="draft-workspace"),
    )


def test_plan_task_projects_team_without_raw_subagent_config() -> None:
    task = PlanTaskSpec(
        key="draft",
        role="coordinator",
        team=_team(),
        tools=("artifact.write_text",),
        execution_mode=NodeExecutionMode.TEAM,
    )

    node = task.to_workflow_node()

    assert node.config["execution_mode"] == "team"
    assert node.config["mas_team"]["id"] == "writing-team"
    assert node.config["mas_team"]["protocol"]["orchestration"] == "declared"
    assert "subagents" not in node.config


def test_plan_task_rejects_team_with_non_team_execution_mode() -> None:
    task = PlanTaskSpec(
        key="draft",
        role="coordinator",
        team=_team(),
        tools=("artifact.write_text",),
        execution_mode=NodeExecutionMode.DIRECT,
    )

    with pytest.raises(WorkflowAdmissionError, match=r"team.*execution_mode.*team"):
        task.to_workflow_node()


def test_execution_plan_blueprint_preserves_native_mas_specs() -> None:
    goal = GoalSpec(objective="write", available_tools=("artifact.write_text",))
    plan = ExecutionPlan(
        name="native-mas-plan",
        goal=goal,
        tasks=(
            PlanTaskSpec(
                key="draft",
                role="coordinator",
                team=_team(),
                tools=("artifact.write_text",),
                execution_mode=NodeExecutionMode.TEAM,
            ),
        ),
    )

    # Data projection remains available to declared workflows and old readers.
    blueprint = plan.to_blueprint()
    restored = PlanTaskSpec.from_workflow_node(blueprint.nodes[0])
    assert restored.team == _team()
    assert restored.to_workflow_node() == blueprint.nodes[0]
    assert blueprint.nodes[0].config["execution_mode"] == "team"
    with pytest.raises(WorkflowAdmissionError, match="single-agent tasks or explicit recipe expansions"):
        plan.to_goal_workflow_proposal()


@pytest.mark.asyncio
async def test_model_planner_accepts_native_team_payload() -> None:
    writer = _team().members[0]
    payload = {"name": "model-leaf-plan", "rationale": "main selected the writer", "tasks": [{
        "key": "draft", "role": writer.role, "description": "Draft the requested report.",
        "tools": ["artifact.write_text"], "agent": writer.model_dump(mode="json"),
        "execution_mode": "subagent",
    }]}
    provider = MockProvider(scripted=[ScriptedTurn(content=json.dumps(payload))])
    goal = GoalSpec(objective="write with explicit members", available_tools=("artifact.write_text",))
    plan = await ModelGoalPlanner(provider).initial_plan(goal)
    assert plan.tasks[0].agent == writer and plan.tasks[0].team is None
    assert plan.tasks[0].tools == writer.tools == ("artifact.write_text",)
    node = plan.to_goal_workflow_proposal().blueprint.nodes[0]
    assert node.config["execution_mode"] == "subagent"
    assert node.config["mas_agent"]["id"] == "writer"
    assert "mas_team" not in node.config
    rejected = {"name": "retired-model-team", "tasks": [{
        "key": "draft", "role": "coordinator", "tools": ["artifact.write_text"],
        "team": _team().model_dump(mode="json"), "execution_mode": "team",
    }]}
    old_provider = MockProvider(scripted=[ScriptedTurn(content=json.dumps(rejected))])
    with pytest.raises(PlannerOutputError, match="cannot contain a nested TEAM"):
        await ModelGoalPlanner(old_provider).initial_plan(goal)
    assert len(old_provider.invocations) == 1


def test_team_member_tools_must_be_allowed_by_task_tools() -> None:
    with pytest.raises(ValueError, match="declares tools but task allows no tools"):
        PlanTaskSpec(
            key="draft",
            role="coordinator",
            team=_team(),
        )
