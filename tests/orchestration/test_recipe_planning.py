"""Recipe expansion preserves exactly the user's executable leaf contracts."""

from __future__ import annotations

import pytest

from hydramind.control import GoalArtifactQualityContract, TaskContract, WorkflowBlueprint
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.orchestration.planning_contracts import (
    GoalSpec,
    PlanDelta,
    PlannerOutputError,
    PlanRecipeInstance,
    PlanTaskSpec,
    admit_goal_plan,
)
from hydramind.orchestration.planning_payloads import execution_plan_from_payload


def _goal(*, pipeline=True):
    first = PlanTaskSpec(key="read", description="source task", tools=("test.echo",),
                         execution_mode="subagent", contract=TaskContract(objective="read exactly"))
    second = PlanTaskSpec(key="write", requires=("read",) if pipeline else (),
                          contract=TaskContract(objective="write exactly"))
    return GoalSpec(objective="use recipe", available_tools=("test.echo",),
                    recipes=(WorkflowBlueprint(name="pair", nodes=(first.to_workflow_node(), second.to_workflow_node())),))


@pytest.mark.parametrize("pipeline", [True, False])
def test_pure_pipeline_broadcast_expansion_and_manual_digest(pipeline):
    goal = _goal(pipeline=pipeline)
    plan = execution_plan_from_payload({"name": "expanded", "tasks": [], "recipe_instances": [
        {"recipe_name": "pair", "instance_id": "one"},
        {"recipe_name": "pair", "instance_id": "two"},
    ]}, goal)
    assert [task.key for task in plan.tasks] == ["one/read", "one/write", "two/read", "two/write"]
    expected = WorkflowBlueprint(name="expanded", nodes=tuple(
        node.model_copy(update={"key": f"{prefix}/{node.key}",
                                "requires": tuple(f"{prefix}/{key}" for key in node.requires)})
        for prefix in ("one", "two") for node in goal.recipes[0].nodes
    ))
    assert workflow_blueprint_digest(plan.to_blueprint()) == workflow_blueprint_digest(expected)
    assert plan.tasks[0].contract.objective == "read exactly"
    assert plan.tasks[1].contract.objective == "write exactly"
    assert plan.tasks[0].execution_mode.value == "subagent"
    assert all("recipe" not in task.config for task in plan.tasks)
    assert plan.recipe_instances[0].entry_keys == (("one/read",) if pipeline else ("one/read", "one/write"))


@pytest.mark.parametrize("attack", ["unknown", "duplicate", "entry", "namespace", "extra_field"])
def test_main_recipe_reference_cannot_fabricate_or_shadow_members(attack):
    request = {"recipe_name": "pair", "instance_id": "one"}
    requests = [request]
    tasks = []
    if attack == "unknown":
        request["recipe_name"] = "not-user-declared"
    elif attack == "duplicate":
        requests.append(dict(request))
    elif attack == "entry":
        request["entry_requires"] = {"write": ["other"]}
    elif attack == "namespace":
        tasks = [{"key": "one/extra", "role": "executor", "execution_mode": "direct", "tools": []}]
    else:
        request["nodes"] = [{"key": "agent-invented"}]
    with pytest.raises(PlannerOutputError):
        execution_plan_from_payload({"tasks": tasks, "recipe_instances": requests}, _goal())


@pytest.mark.parametrize("attack", ["empty", "duplicate", "tool", "cycle", "unknown_dependency", "team"])
def test_user_recipe_declarations_require_valid_leaf_dags(attack):
    goal = _goal()
    source = goal.recipes[0]
    if attack == "empty":
        sources = (source.model_copy(update={"nodes": ()}),)
    elif attack == "duplicate":
        sources = (source, source)
    elif attack == "tool":
        goal = goal.model_copy(update={"available_tools": ()})
        sources = (source,)
    else:
        node = source.nodes[0]
        if attack == "cycle":
            node = node.model_copy(update={"requires": ("write",)})
        elif attack == "unknown_dependency":
            node = node.model_copy(update={"requires": ("ghost",)})
        else:
            node = node.model_copy(update={"config": {**node.config, "execution_mode": "team"}})
        sources = (source.model_copy(update={"nodes": (node, source.nodes[1])}),)
    with pytest.raises(PlannerOutputError):
        execution_plan_from_payload({"tasks": [], "recipe_instances": [
            {"recipe_name": "pair", "instance_id": "one"}]}, goal.model_copy(update={"recipes": sources}))


def test_recipe_leaf_quality_owner_must_be_explicit_not_injected_by_goal():
    quality = GoalArtifactQualityContract()
    for declared in (False, True):
        task = PlanTaskSpec(key="write", goal_quality_target=True,
                            contract=TaskContract(expected_artifacts=("report.md",),
                                                  quality_contract=quality if declared else None))
        goal = GoalSpec(objective="quality", expected_artifacts=("report.md",), quality_contract=quality,
                        recipes=(WorkflowBlueprint(name="quality", nodes=(task.to_workflow_node(),)),))
        payload = {"tasks": [], "recipe_instances": [{"recipe_name": "quality", "instance_id": "one"}]}
        if declared:
            plan = execution_plan_from_payload(payload, goal)
            assert plan.tasks[0].contract.quality_contract == quality
            assert admit_goal_plan(plan) == plan
        else:
            with pytest.raises(PlannerOutputError, match="differs from user declaration"):
                execution_plan_from_payload(payload, goal)


def test_delta_expands_and_cancels_only_explicit_instances():
    plan = execution_plan_from_payload({"tasks": [], "recipe_instances": [
        {"recipe_name": "pair", "instance_id": "one"}]}, _goal())
    second = plan.apply_delta(PlanDelta(add_recipe_instances=(PlanRecipeInstance(
        recipe_name="pair", instance_id="two", entry_requires={"read": ("one/write",)},
    ),)))
    assert second.tasks[2].requires == ("one/write",)
    cancelled = second.apply_delta(PlanDelta(cancel_recipe_instances=("two",)))
    assert cancelled.tasks == plan.tasks
    assert cancelled.recipe_instances == plan.recipe_instances
    with pytest.raises(PlannerOutputError):
        plan.apply_delta(PlanDelta(cancel_recipe_instances=("unknown",)))


def test_initial_recipe_boundary_rejects_nonexit_output_reference():
    with pytest.raises(PlannerOutputError, match="exit"):
        execution_plan_from_payload({"tasks": [
            {"key": "outside", "role": "executor", "execution_mode": "direct", "tools": [], "requires": ["one/read"]}],
            "recipe_instances": [{"recipe_name": "pair", "instance_id": "one"}]}, _goal())


@pytest.mark.asyncio
async def test_main_internal_recipe_rewrite_consumes_reserved_round_without_business_write(tmp_path):
    import json

    from hydramind.control import RuntimeDecisionKind, SqliteSessionStore
    from hydramind.testing import MockProvider, ScriptedTurn
    from tests.orchestration.test_recipe_execution import _agent, _recipe, _selection
    from tests.orchestration.test_turn_limit_ends_loop import _echo_registry

    provider = MockProvider(scripted=[
        ScriptedTurn(content=_selection("first")),
        ScriptedTurn(content="member research"), ScriptedTurn(content="member writing"),
        ScriptedTurn(content=json.dumps({"update_tasks": [{
            "key": "first/research", "role": "recipe-researcher", "description": "invented rewrite",
            "execution_mode": "subagent", "tools": ["test.echo"]}]})),
        ScriptedTurn(content=json.dumps({"complete": True, "result_nodes": ["first/write"]})),
    ])
    store = SqliteSessionStore(tmp_path / "rounds.sqlite")
    agent = _agent(provider, store, _echo_registry([]))
    session = await agent.start_goal(GoalSpec(objective="protect recipe", available_tools=("test.echo",),
                                             recipes=(_recipe(pipeline=True),)))
    initial_blueprint, initial_binding = session.workflow_blueprint, session.recipe_instances
    result = await agent.run_session(session.id)
    final = await store.get(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    assert final is not None
    assert final.decision_rounds_used == 3
    assert [fact.round for fact in final.decisions] == [1, 3]
    assert final.workflow_blueprint == initial_blueprint
    assert final.recipe_instances == initial_binding
    assert "workflow_revisions" not in final.metadata
    assert all(len(node.attempts) == 1 for node in final.nodes.values())
    assert [call["role"] for call in provider.invocations] == ["planner", "recipe-researcher", "recipe-writer", "planner", "planner"]
