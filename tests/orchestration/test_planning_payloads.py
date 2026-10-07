"""Planner payload normalization boundary tests."""

from __future__ import annotations

import pytest

import hydramind.orchestration.planning_contracts as planning_contracts_module
import hydramind.orchestration.planning_payloads as planning_payloads_module
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.orchestration import GoalSpec
from hydramind.orchestration.planning import PlanTaskSpec
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.orchestration.planning_payloads import (
    execution_plan_from_payload,
    plan_delta_from_payload,
    strict_json_object,
    truncate_planner_response,
)


def test_strict_json_object_accepts_embedded_object() -> None:
    assert strict_json_object("analysis\n{\"ok\": true}\ntrailer") == {"ok": True}


def test_truncate_planner_response_keeps_bounded_repair_payload() -> None:
    payload = "x" * 13000

    truncated = truncate_planner_response(payload)

    assert len(truncated) < len(payload)
    assert truncated.startswith("x" * 12000)
    assert truncated.endswith("\n...[truncated]")


def test_execution_plan_payload_rejects_undeclared_tools() -> None:
    goal = GoalSpec(objective="write report", available_tools=("search.web",))
    payload = {
        "tasks": [
            {
                "key": "research",
                "role": "researcher",
                "execution_mode": "direct",
                "tools": ["image.generate"],
            }
        ]
    }

    with pytest.raises(PlannerOutputError, match="uses undeclared tool"):
        execution_plan_from_payload(payload, goal)


def test_execution_plan_payload_preserves_native_team_and_goal_artifacts() -> None:
    goal = GoalSpec(
        objective="write report",
        available_tools=("search.web",),
        expected_artifacts=("report.md",),
    )
    payload = {
        "name": "goal-report",
        "tasks": [
            {
                "key": "research",
                "role": "researcher",
                "tools": ["search.web"],
                "expected_artifacts": ["report.md"],
                "execution_mode": "team",
                "team": {
                    "id": "research-team",
                    "tools": ["search.web"],
                    "members": [
                        {
                            "id": "researcher",
                            "role": "researcher",
                            "tools": ["search.web"],
                        }
                    ],
                    "protocol": {
                        "orchestration": "declared",
                        "mode": "team",
                        "topology": "broadcast",
                        "aggregation": "collect",
                        "arbitration": "none",
                    },
                },
            }
        ],
    }

    plan = execution_plan_from_payload(payload, goal)

    assert plan.name == "goal-report"
    assert plan.tasks[0].team is not None
    assert plan.tasks[0].team.id == "research-team"
    assert plan.tasks[0].contract.expected_artifacts == ("report.md",)


def test_plan_delta_payload_uses_feedback_when_refs_omitted() -> None:
    goal = GoalSpec(objective="revise")
    delta = plan_delta_from_payload(
        {"add_tasks": [{"key": "review", "role": "reviewer", "execution_mode": "direct"}]},
        goal,
        ("quality failed",),
    )

    assert delta.feedback_refs == ("quality failed",)
    assert delta.add_tasks[0].key == "review"


def test_planner_payload_rejects_non_string_list_items() -> None:
    goal = GoalSpec(objective="write")

    with pytest.raises(PlannerOutputError, match="string"):
        execution_plan_from_payload(
            {
                "tasks": [
                    {
                        "key": "write",
                        "role": "writer",
                        "execution_mode": "direct",
                        "requires": [123],
                    }
                ]
            },
            goal,
        )


def test_plan_task_rejects_reserved_config_shadow() -> None:
    task = PlanTaskSpec(
        key="write",
        tools=("artifact.write_text",),
        config={"tools": ["attacker.tool"]},
    )

    with pytest.raises(WorkflowAdmissionError, match="reserved"):
        task.to_workflow_node()


def _defect(*_args: object, **_kwargs: object) -> None:
    raise ValueError("defect inside admission code")


def test_plan_payload_admission_defect_propagates_unrewritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal = GoalSpec(objective="write report")
    payload = {"tasks": [{"key": "work", "role": "writer", "execution_mode": "direct"}]}
    monkeypatch.setattr(planning_payloads_module, "admit_goal_plan", _defect)

    with pytest.raises(ValueError, match="defect inside admission code") as raised:
        execution_plan_from_payload(payload, goal)
    assert raised.type is ValueError


def test_plan_delta_admission_defect_propagates_unrewritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal = GoalSpec(objective="write report")
    plan = execution_plan_from_payload(
        {"tasks": [{"key": "work", "role": "writer", "execution_mode": "direct"}]}, goal
    )
    delta = plan_delta_from_payload(
        {"add_tasks": [{"key": "more", "role": "writer", "execution_mode": "direct"}]}, goal, ()
    )
    monkeypatch.setattr(planning_contracts_module, "validate_requires", _defect)

    with pytest.raises(ValueError, match="defect inside admission code") as raised:
        plan.apply_delta(delta)
    assert raised.type is ValueError
