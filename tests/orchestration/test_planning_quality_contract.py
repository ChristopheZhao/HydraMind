"""GoalSpec.quality_contract projection onto agent plans and apply_delta.

The goal->plan quality-contract + expected-artifacts projection is a surviving
feature (``with_goal_quality_contract`` / ``with_goal_expected_artifacts`` in
``planning_contracts``), exercised here through the agent planner
(``ModelGoalPlanner`` over a scripted ``MockProvider``) and the projection helper
directly -- there is no rule-based planner anymore.
"""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    GoalArtifactQualityContract,
    SemanticRubric,
    SemanticRubricCheck,
    TaskContract,
)
from hydramind.orchestration import (
    ExecutionPlan,
    GoalSpec,
    ModelGoalPlanner,
    PlanDelta,
    PlanTaskSpec,
)
from hydramind.orchestration.planning_contracts import (
    PlannerOutputError,
    with_goal_quality_contract,
)
from hydramind.testing import MockProvider, ScriptedTurn


def _quality() -> GoalArtifactQualityContract:
    return GoalArtifactQualityContract(
        semantic_rubric=SemanticRubric(checks=(
            SemanticRubricCheck(name="clarity", description="Clear and well-supported report"),
        )),
    )


def _planner_for(
    *task_keys: str,
    expected_artifacts: tuple[str, ...] = (),
    quality_target_key: str | None = None,
) -> ModelGoalPlanner:
    """A scripted agent planner returning a deterministic plan with given tasks."""
    payload = {
        "tasks": [
            {
                "key": key,
                "role": "executor",
                "execution_mode": "direct",
                "description": f"do {key}",
                "expected_artifacts": list(expected_artifacts)
                if key == quality_target_key
                else [],
                "goal_quality_target": key == quality_target_key,
            }
            for key in task_keys
        ],
    }
    backend = MockProvider(scripted=[ScriptedTurn(content=json.dumps(payload))])
    return ModelGoalPlanner(backend)


@pytest.mark.asyncio
async def test_agent_plan_attaches_quality_contract_to_explicit_target() -> None:
    quality = _quality()
    goal = GoalSpec(
        objective="produce report",
        expected_artifacts=("report.md",),
        quality_contract=quality,
    )

    plan = await _planner_for(
        "research",
        "write",
        expected_artifacts=("report.md",),
        quality_target_key="write",
    ).initial_plan(goal)

    assert plan.tasks[0].contract.quality_contract is None
    assert plan.tasks[-1].contract.quality_contract == quality


@pytest.mark.asyncio
async def test_agent_plan_single_explicit_target_carries_quality_contract() -> None:
    quality = _quality()
    goal = GoalSpec(
        objective="produce a single artifact",
        expected_artifacts=("only.md",),
        quality_contract=quality,
    )

    plan = await _planner_for(
        "work",
        expected_artifacts=("only.md",),
        quality_target_key="work",
    ).initial_plan(goal)

    assert len(plan.tasks) == 1
    assert plan.tasks[0].key == "work"
    assert plan.tasks[0].contract.quality_contract == quality


@pytest.mark.asyncio
async def test_apply_delta_preserves_quality_contract_when_last_task_unchanged() -> None:
    quality = _quality()
    goal = GoalSpec(
        objective="ship blog",
        expected_artifacts=("blog.md",),
        quality_contract=quality,
    )
    plan = await _planner_for(
        "plan",
        "write",
        expected_artifacts=("blog.md",),
        quality_target_key="write",
    ).initial_plan(goal)

    revised = plan.apply_delta(
        PlanDelta(
            update_tasks=(
                PlanTaskSpec(key="plan", role="planner", description="updated"),
            ),
            rationale="touch plan only",
        )
    )

    assert revised.tasks[-1].key == "write"
    assert revised.tasks[-1].contract.quality_contract == quality


@pytest.mark.asyncio
async def test_apply_delta_does_not_move_quality_contract_to_new_tail_task() -> None:
    quality = _quality()
    goal = GoalSpec(
        objective="ship blog",
        expected_artifacts=("blog.md",),
        quality_contract=quality,
    )
    plan = await _planner_for(
        "write",
        expected_artifacts=("blog.md",),
        quality_target_key="write",
    ).initial_plan(goal)
    assert plan.tasks[-1].contract.quality_contract == quality

    revised = plan.apply_delta(
        PlanDelta(
            add_tasks=(
                PlanTaskSpec(
                    key="polish",
                    role="reviewer",
                    requires=("write",),
                ),
            ),
            rationale="add reviewer at tail",
        )
    )

    assert revised.tasks[-1].key == "polish"
    assert revised.tasks[0].contract.quality_contract == quality
    assert revised.tasks[-1].contract.quality_contract is None


def test_with_goal_quality_contract_is_idempotent() -> None:
    quality = _quality()
    goal = GoalSpec(
        objective="ship",
        suggested_tasks=(PlanTaskSpec(key="write", role="writer"),),
        quality_contract=quality,
    )
    plan = ExecutionPlan(
        name="goal-ship",
        goal=goal,
        tasks=(PlanTaskSpec(key="write", role="writer", goal_quality_target=True),),
    )
    once = with_goal_quality_contract(plan)
    twice = with_goal_quality_contract(once)
    assert once == twice
    assert once.tasks[0].contract.quality_contract == quality


def test_goal_quality_contract_requires_explicit_task_binding() -> None:
    plan = ExecutionPlan(
        name="goal-ship",
        goal=GoalSpec(objective="ship", quality_contract=_quality()),
        tasks=(PlanTaskSpec(key="write", role="writer"),),
    )

    with pytest.raises(ValueError, match="explicit"):
        with_goal_quality_contract(plan)


def test_goal_expected_artifacts_require_explicit_task_contract() -> None:
    plan = ExecutionPlan(
        name="goal-ship",
        goal=GoalSpec(objective="ship", expected_artifacts=("out.md",)),
        tasks=(PlanTaskSpec(key="write", role="writer"),),
    )

    with pytest.raises(PlannerOutputError, match="explicit"):
        plan.apply_delta(PlanDelta())


def test_goal_quality_target_must_own_goal_expected_artifacts() -> None:
    goal = GoalSpec(
        objective="ship",
        expected_artifacts=("out.md",),
        quality_contract=_quality(),
    )
    plan = ExecutionPlan(
        name="goal-ship",
        goal=goal,
        tasks=(
            PlanTaskSpec(
                key="quality-target",
                role="reviewer",
                goal_quality_target=True,
            ),
            PlanTaskSpec(
                key="artifact-owner",
                role="writer",
                contract=TaskContract(expected_artifacts=("out.md",)),
            ),
        ),
    )

    with pytest.raises(PlannerOutputError, match=r"quality target.*expected_artifacts"):
        plan.apply_delta(PlanDelta())


@pytest.mark.asyncio
async def test_apply_delta_raises_when_removing_all_tasks_with_quality_contract() -> None:
    quality = _quality()
    goal = GoalSpec(
        objective="ship",
        expected_artifacts=("out.md",),
        quality_contract=quality,
    )
    plan = await _planner_for(
        "write",
        expected_artifacts=("out.md",),
        quality_target_key="write",
    ).initial_plan(goal)

    with pytest.raises(PlannerOutputError):
        plan.apply_delta(PlanDelta(remove_task_keys=("write",)))
