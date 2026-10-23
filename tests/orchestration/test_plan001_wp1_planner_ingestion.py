"""PLAN-20260809-001 WP1 group A: planner ingestion states semantics or fails closed.

Model output must declare ``role``, ``execution_mode`` and, for a team, the full
``protocol`` (orchestration / mode / topology / aggregation / arbitration). A miss
raises ``PlannerOutputError`` after the one model call and the plan is not
executable; nothing repairs it (PLAN-20261002-001 WP2b). Nothing here infers a
value from description or falls back to a default.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.orchestration import GoalSpec, ModelGoalPlanner
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.orchestration.planning_payloads import execution_plan_from_payload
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
    plan = execution_plan_from_payload(
        json.loads(_payload(_team_task())), GoalSpec(objective="explicit")
    )
    task = plan.tasks[0]
    assert task.role == "researcher"
    assert task.execution_mode.value == "team"
    assert task.team is not None
    assert task.team.protocol.model_dump(mode="json") == {
        **_PROTOCOL,
        "metadata": {},
    }


@pytest.mark.parametrize(
    "axis", ["orchestration", "mode", "topology", "aggregation", "arbitration"]
)
def test_partial_protocol_names_the_missing_axis(axis: str) -> None:
    protocol = {key: value for key, value in _PROTOCOL.items() if key != axis}
    task = _team_task(team={**_team_task()["team"], "protocol": protocol})
    with pytest.raises(PlannerOutputError, match=rf"missing explicit field\(s\): \[{axis!r}\]"):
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
