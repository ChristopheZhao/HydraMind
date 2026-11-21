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


def test_plan_task_rejects_retired_team_projection() -> None:
    assert tuple(mode.value for mode in NodeExecutionMode) == ("direct", "subagent")
    task = PlanTaskSpec(
        key="draft",
        role="coordinator",
        team=_team(),
        tools=("artifact.write_text",),
    )

    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        task.to_workflow_node()


def test_plan_task_rejects_team_with_non_team_execution_mode() -> None:
    task = PlanTaskSpec(
        key="draft",
        role="coordinator",
        team=_team(),
        tools=("artifact.write_text",),
        execution_mode=NodeExecutionMode.DIRECT,
    )

    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        task.to_workflow_node()


def test_execution_plan_blueprint_rejects_retired_team_nodes() -> None:
    from hydramind.control import WorkflowNodeSpec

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
            ),
        ),
    )

    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        plan.to_blueprint()
    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        plan.to_goal_workflow_proposal()

    legacy_mode_node = WorkflowNodeSpec(
        key="draft",
        role="coordinator",
        config={
            "execution_mode": "team",
            "tools": ["artifact.write_text"],
            "mas_team": _team().model_dump(mode="json"),
        },
    )
    with pytest.raises(WorkflowAdmissionError, match="invalid execution_mode"):
        PlanTaskSpec.from_workflow_node(legacy_mode_node)

    legacy_team_payload_node = WorkflowNodeSpec(
        key="draft",
        role="coordinator",
        config={
            "execution_mode": "subagent",
            "tools": ["artifact.write_text"],
            "mas_team": _team().model_dump(mode="json"),
        },
    )
    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        PlanTaskSpec.from_workflow_node(legacy_team_payload_node)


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
