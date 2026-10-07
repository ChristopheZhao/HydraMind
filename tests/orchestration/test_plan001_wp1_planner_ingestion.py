"""PLAN-20260809-001 WP1 group A: planner ingestion states semantics or fails closed.

Model output must declare ``role``, ``execution_mode`` and, for a team, the full
``protocol`` (orchestration / mode / topology / aggregation / arbitration). A miss goes through the
EXISTING one-shot semantic repair pass (PLAN-002 ``phase="semantic_repair"``); a
second miss raises ``PlannerOutputError`` and the plan is not executable. Nothing here
infers a value from description or falls back to a default.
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
async def test_semantic_repair_supplying_the_missing_field_once_succeeds() -> None:
    first = _payload({"key": "work", "role": "researcher"})  # no execution_mode
    repaired = _payload({"key": "work", "role": "researcher", "execution_mode": "direct"})
    backend = MockProvider(scripted=[ScriptedTurn(content=first), ScriptedTurn(content=repaired)])

    plan = await ModelGoalPlanner(backend, max_json_repairs=1).initial_plan(
        GoalSpec(objective="repair once")
    )

    assert plan.tasks[0].execution_mode.value == "direct"
    diagnostics = plan.metadata["planner_diagnostics"]
    assert diagnostics["phases"] == ["initial", "semantic_repair"]
    assert diagnostics["repair_count"] == 1
    assert len(backend.invocations) == 2
    repair_message = backend.invocations[1]["messages"][0].content
    assert "task 'work' is missing execution_mode" in repair_message


@pytest.mark.asyncio
async def test_second_miss_after_semantic_repair_fails_closed() -> None:
    first = _payload({"key": "work", "execution_mode": "direct"})  # no role
    still_missing = _payload({"key": "work", "execution_mode": "direct", "description": "x"})
    backend = MockProvider(
        scripted=[ScriptedTurn(content=first), ScriptedTurn(content=still_missing)]
    )

    with pytest.raises(PlannerOutputError, match="role is required; planner plan repair failed") as exc:
        await ModelGoalPlanner(backend, max_json_repairs=1).initial_plan(
            GoalSpec(objective="repair twice")
        )

    assert "task 'work' role is required" in str(exc.value)
    # Exactly one repair attempt: the cumulative PLAN-002 budget is unchanged.
    assert len(backend.invocations) == 2


@pytest.mark.asyncio
async def test_repair_budget_zero_fails_closed_without_a_second_call() -> None:
    backend = MockProvider(scripted=[ScriptedTurn(content=_payload({"key": "work", "role": "r"}))])

    with pytest.raises(PlannerOutputError, match="missing execution_mode"):
        await ModelGoalPlanner(backend, max_json_repairs=0).initial_plan(GoalSpec(objective="0"))

    assert len(backend.invocations) == 1
