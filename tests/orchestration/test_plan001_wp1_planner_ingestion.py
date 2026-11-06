"""Explicit historical TEAM grammar and current single-member main ingestion."""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.control import WorkflowBlueprint
from hydramind.control.workflow_contract import validate_workflow_blueprint
from hydramind.orchestration import GoalSpec, ModelGoalPlanner, NodeExecutionMode, PlanTaskSpec
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.orchestration.planning_payloads import execution_plan_from_payload, team_from_payload
from hydramind.testing import MockProvider, ScriptedTurn

_PROTOCOL: dict[str, Any] = {
    "orchestration": "declared",
    "mode": "team",
    "topology": "broadcast",
    "aggregation": "collect",
    "arbitration": "none",
}


def _team_task(**overrides: Any) -> dict[str, Any]:
    task: dict[str, Any] = {
        "key": "work",
        "role": "researcher",
        "execution_mode": "team",
        "team": {
            "id": "planned-team",
            "members": [{"id": "lead", "role": "lead"}, {"id": "helper", "role": "helper"}],
            "protocol": dict(_PROTOCOL),
        },
    }
    task.update(overrides)
    return task


def _payload(*tasks: dict[str, Any]) -> str:
    return json.dumps({"name": "plan", "rationale": "model", "tasks": list(tasks)})


def test_explicit_role_mode_and_protocol_project() -> None:
    raw = _team_task()
    team = team_from_payload(raw["team"], task_key=raw["key"])
    task = PlanTaskSpec(key=raw["key"], role=raw["role"], team=team,
                        execution_mode=NodeExecutionMode.TEAM)
    blueprint = WorkflowBlueprint(name="declared-explicit", nodes=(task.to_workflow_node(),))
    validate_workflow_blueprint(blueprint)
    assert task.role == "researcher"
    assert task.execution_mode.value == "team"
    assert task.team is not None
    assert task.team.protocol.model_dump(mode="json") == {**_PROTOCOL, "metadata": {}}
    with pytest.raises(PlannerOutputError, match="cannot contain a nested TEAM"):
        execution_plan_from_payload(json.loads(_payload(raw)), GoalSpec(objective="explicit"))


@pytest.mark.parametrize(
    "axis", ["orchestration", "mode", "topology", "aggregation", "arbitration"]
)
def test_partial_protocol_names_the_missing_axis(axis: str) -> None:
    protocol = {key: value for key, value in _PROTOCOL.items() if key != axis}
    task = _team_task(team={**_team_task()["team"], "protocol": protocol})
    # The historical/declarative schema retains all five explicit-axis checks.
    with pytest.raises(PlannerOutputError, match=rf"missing explicit field\(s\): \[{axis!r}\]"):
        team_from_payload(task["team"], task_key=task["key"])
    # None of these protocol payloads is a new main execution permission.
    with pytest.raises(PlannerOutputError, match="cannot contain a nested TEAM"):
        execution_plan_from_payload(json.loads(_payload(task)), GoalSpec(objective="partial"))


@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({"key": "work", "execution_mode": "direct"}, "role is required"),
        ({"key": "work", "role": "   ", "execution_mode": "direct"}, "role must not be empty"),
        ({"key": "work", "role": "researcher"}, "missing execution_mode"),
        ({"key": "work", "role": "researcher", "execution_mode": "team", "team": {"id": "t", "members": [{"id": "a", "role": "a"}]}}, "missing protocol"),
    ],
)
def test_missing_semantics_are_not_inferred(task: dict[str, Any], reason: str) -> None:
    if task.get("execution_mode") == "team":
        with pytest.raises(PlannerOutputError, match=reason):
            team_from_payload(task["team"], task_key=task["key"])
        with pytest.raises(PlannerOutputError, match="cannot contain a nested TEAM"):
            execution_plan_from_payload(json.loads(_payload(task)), GoalSpec(objective="no inference"))
    else:
        with pytest.raises(PlannerOutputError, match=reason):
            execution_plan_from_payload(json.loads(_payload(task)), GoalSpec(objective="no inference"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({"key": "work", "role": "researcher"}, "missing execution_mode"),
        ({"key": "work", "execution_mode": "direct"}, "role is required"),
    ],
)
async def test_missing_semantics_are_refused_after_one_call(
    task: dict[str, Any], reason: str
) -> None:
    completed = _payload({"key": "work", "role": "researcher", "execution_mode": "direct"})
    backend = MockProvider(
        scripted=[ScriptedTurn(content=_payload(task)), ScriptedTurn(content=completed)]
    )

    with pytest.raises(PlannerOutputError, match=reason):
        await ModelGoalPlanner(backend).initial_plan(GoalSpec(objective="no repair"))

    assert len(backend.invocations) == 1
