"""Pure expansion and source validation for user-declared workflow recipes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hydramind.control.models import RecipeInstanceBinding, WorkflowBlueprint
from hydramind.control.workflow_contract import WorkflowAdmissionError, validate_workflow_blueprint

if TYPE_CHECKING:
    from hydramind.orchestration.planning_contracts import (
        GoalSpec,
        PlanRecipeInstance,
        PlanTaskSpec,
    )


def recipe_membership(source: WorkflowBlueprint, instance_id: str) -> RecipeInstanceBinding:
    keys = tuple(node.key for node in source.nodes)
    parents = {key for node in source.nodes for key in node.requires}
    return RecipeInstanceBinding(
        recipe_name=source.name, instance_id=instance_id,
        node_keys=tuple(f"{instance_id}/{key}" for key in keys),
        entry_keys=tuple(f"{instance_id}/{node.key}" for node in source.nodes if not node.requires),
        exit_keys=tuple(f"{instance_id}/{key}" for key in keys if key not in parents),
    )


def validate_recipe_sources(goal: GoalSpec) -> None:
    from hydramind.orchestration.planning_contracts import PlanTaskSpec

    names: set[str] = set()
    for source in goal.recipes:
        if source.name in names or not source.nodes:
            raise WorkflowAdmissionError("recipes must have unique names and non-empty nodes")
        if source.result_nodes is not None:
            raise WorkflowAdmissionError("recipe sources must not declare result_nodes")
        names.add(source.name)
        validate_workflow_blueprint(source)
        for node in source.nodes:
            task = PlanTaskSpec.from_workflow_node(node)
            if task.team is not None or task.execution_mode.value == "team":
                raise WorkflowAdmissionError("recipe nodes must be direct or subagent leaves")
            if set(task.tools) - set(goal.available_tools):
                raise WorkflowAdmissionError(f"recipe {source.name!r} uses undeclared tools")


def expand_recipe_instances(
    goal: GoalSpec, requests: tuple[PlanRecipeInstance, ...],
) -> tuple[tuple[PlanTaskSpec, ...], tuple[RecipeInstanceBinding, ...]]:
    from hydramind.orchestration.planning_contracts import PlanTaskSpec

    sources = {source.name: source for source in goal.recipes}
    tasks: list[PlanTaskSpec] = []
    bindings: list[RecipeInstanceBinding] = []
    for request in requests:
        source = sources.get(request.recipe_name)
        if source is None:
            raise WorkflowAdmissionError(f"unknown recipe {request.recipe_name!r}")
        if source.result_nodes is not None:
            raise WorkflowAdmissionError("recipe sources must not declare result_nodes")
        binding = recipe_membership(source, request.instance_id)
        entries = {node.key for node in source.nodes if not node.requires}
        if set(request.entry_requires) - entries:
            raise WorkflowAdmissionError("recipe external dependencies must target entry nodes")
        for source_node in source.nodes:
            requires = tuple(f"{request.instance_id}/{key}" for key in source_node.requires)
            requires += request.entry_requires.get(source_node.key, ())
            tasks.append(PlanTaskSpec.from_workflow_node(source_node.model_copy(update={
                "key": f"{request.instance_id}/{source_node.key}", "requires": requires,
            })))
        bindings.append(binding)
    return tuple(tasks), tuple(bindings)


def validate_recipe_expansion(
    goal: GoalSpec, blueprint: WorkflowBlueprint, bindings: tuple[RecipeInstanceBinding, ...],
) -> None:
    from hydramind.control.recipe_instances import validate_recipe_bindings

    validate_recipe_bindings(blueprint, bindings)
    sources = {source.name: source for source in goal.recipes}
    nodes = {node.key: node for node in blueprint.nodes}
    ids: set[str] = set()
    owned: set[str] = set()
    for binding in bindings:
        if not binding.instance_id.strip() or "/" in binding.instance_id:
            raise WorkflowAdmissionError("recipe instance_id must be non-empty and contain no '/' ")
        if binding.instance_id in ids:
            raise WorkflowAdmissionError("recipe instance ids must be unique")
        ids.add(binding.instance_id)
        source = sources.get(binding.recipe_name)
        if source is None or binding != recipe_membership(source, binding.instance_id):
            raise WorkflowAdmissionError("recipe binding does not match its user-declared source")
        if source.result_nodes is not None:
            raise WorkflowAdmissionError("recipe sources must not declare result_nodes")
        if owned.intersection(binding.node_keys):
            raise WorkflowAdmissionError("recipe instances overlap")
        owned.update(binding.node_keys)
        namespace = f"{binding.instance_id}/"
        if any(key.startswith(namespace) and key not in binding.node_keys for key in nodes):
            raise WorkflowAdmissionError("recipe namespace contains an undeclared member")
        for source_node in source.nodes:
            key = f"{binding.instance_id}/{source_node.key}"
            actual = nodes.get(key)
            requires = tuple(f"{binding.instance_id}/{parent}" for parent in source_node.requires)
            expected = source_node.model_copy(update={"key": key, "requires": requires})
            if actual is None:
                raise WorkflowAdmissionError("recipe instance is missing a declared node")
            if key in binding.entry_keys:
                if any(parent in binding.node_keys for parent in actual.requires):
                    raise WorkflowAdmissionError("recipe entry has an undeclared internal dependency")
                expected = expected.model_copy(update={"requires": actual.requires})
            if actual != expected:
                raise WorkflowAdmissionError("recipe instance node differs from user declaration")
