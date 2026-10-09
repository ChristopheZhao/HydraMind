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

    proposal = plan.to_goal_workflow_proposal()
    restored = ExecutionPlan.from_goal_workflow(
        goal=goal,
        blueprint=proposal.blueprint,
        plan_annotations=proposal.plan_annotations,
    )

    assert restored.tasks[0].team == _team()
    assert restored.to_blueprint().nodes[0].config["execution_mode"] == "team"


@pytest.mark.asyncio
async def test_model_planner_accepts_native_team_payload() -> None:
    payload = {
        "name": "model-team-plan",
        "rationale": "model selected native team",
        "tasks": [
            {
                "key": "draft",
                "role": "coordinator",
                "description": "Draft and review.",
                "tools": ["artifact.write_text"],
                "team": _team().model_dump(mode="json"),
                "execution_mode": "team",
            }
        ],
    }
    planner = ModelGoalPlanner(
        MockProvider(scripted=[ScriptedTurn(content=json.dumps(payload))])
    )

    plan = await planner.initial_plan(
        GoalSpec(
            objective="write with a team",
            available_tools=("artifact.write_text",),
        )
    )

    assert plan.tasks[0].team == _team()
    assert plan.to_blueprint().nodes[0].config["mas_team"]["id"] == "writing-team"


def test_team_member_tools_must_be_allowed_by_task_tools() -> None:
    with pytest.raises(ValueError, match="declares tools but task allows no tools"):
        PlanTaskSpec(
            key="draft",
            role="coordinator",
            team=_team(),
        )
