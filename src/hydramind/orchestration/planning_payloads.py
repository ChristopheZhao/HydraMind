"""Model-planner JSON parsing and payload normalization helpers."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from pydantic import ValidationError

from hydramind.control import NodeResolution, TaskContract
from hydramind.control.workflow_contract import NodeExecutionMode, WorkflowAdmissionError
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.orchestration.planning_contracts import (
    ExecutionPlan,
    GoalSpec,
    PlanDelta,
    PlannerOutputError,
    PlanRecipeInstance,
    PlanTaskSpec,
    admit_goal_plan,
)

_JSON_FENCE_OPEN = "```json"
_JSON_FENCE_CLOSE = "```"


def strict_json_object(content: str) -> dict[str, Any]:
    """The planner output format rule (owner Q1(b), PLAN-20261002-001 WP2b).

    After stripping outer whitespace the whole content is one JSON object, or
    one ```json fenced block whose body is one JSON object. Nothing else is
    accepted and nothing is extracted from surrounding text.
    """

    text = content.strip()
    lines = text.splitlines()
    if (
        len(lines) >= 2
        and lines[0] == _JSON_FENCE_OPEN
        and lines[-1] == _JSON_FENCE_CLOSE
    ):
        text = "\n".join(lines[1:-1])
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PlannerOutputError(
            f"planner returned non-JSON content: {exc.msg}"
        ) from exc
    if not isinstance(payload, dict):
        raise PlannerOutputError("planner response must be a JSON object")
    return payload


def plan_name(objective: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", objective.lower())
    slug = "-".join(words[:6]) or "goal"
    return f"goal-{slug}-{uuid.uuid4().hex[:8]}"


def execution_plan_from_payload(
    payload: dict[str, Any],
    goal: GoalSpec,
) -> ExecutionPlan:
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list):
        raise PlannerOutputError("planner response must include a non-empty tasks list")
    tasks = tuple(task_from_payload(item, goal=goal) for item in raw_tasks)
    try:
        from hydramind.orchestration.recipe_planning import expand_recipe_instances

        recipe_tasks, bindings = expand_recipe_instances(goal, _recipe_requests(payload.get("recipe_instances")))
        tasks += recipe_tasks
    except (ValidationError, WorkflowAdmissionError) as exc:
        raise PlannerOutputError(str(exc)) from exc
    if not tasks:
        raise PlannerOutputError("planner response must include non-empty tasks or recipe_instances")
    name = _optional_string(payload.get("name"), owner="planner plan name")
    rationale = _optional_string(
        payload.get("rationale"), owner="planner plan rationale"
    )
    try:
        return admit_goal_plan(
            ExecutionPlan(
                name=name or plan_name(goal.objective),
                goal=goal,
                tasks=tasks,
                recipe_instances=bindings,
                rationale=rationale or "model planner",
                metadata={"planner": "model"},
            ),
            expected_goal=goal,
        )
    except (ValidationError, WorkflowAdmissionError) as exc:
        raise PlannerOutputError(str(exc)) from exc


def plan_delta_from_payload(
    payload: dict[str, Any],
    goal: GoalSpec,
    feedback: tuple[str, ...],
) -> PlanDelta:
    add_tasks = tuple(task_list_from_payload(payload.get("add_tasks"), goal=goal))
    update_tasks = tuple(
        task_list_from_payload(payload.get("update_tasks"), goal=goal)
    )
    remove_task_keys = string_tuple(payload.get("remove_task_keys"))
    feedback_refs = string_tuple(payload.get("feedback_refs")) or feedback
    rationale = (
        _optional_string(payload.get("rationale"), owner="planner delta rationale")
        or "model planner delta"
    )
    complete = _optional_bool(payload.get("complete"), owner="planner delta complete")
    result_nodes = string_tuple(payload.get("result_nodes"))
    resolution = _resolution_from_payload(payload.get("resolution"))
    accepted_checks = string_tuple(payload.get("accepted_checks"))
    try:
        return PlanDelta(
            add_tasks=add_tasks,
            add_recipe_instances=_recipe_requests(payload.get("add_recipe_instances")),
            cancel_recipe_instances=string_tuple(payload.get("cancel_recipe_instances")),
            update_tasks=update_tasks,
            remove_task_keys=remove_task_keys,
            rationale=rationale,
            feedback_refs=feedback_refs,
            complete=complete,
            result_nodes=result_nodes,
            resolution=resolution,
            accepted_checks=accepted_checks,
        )
    except ValidationError as exc:
        raise PlannerOutputError(f"planner delta is invalid: {exc}") from exc


def _recipe_requests(raw: Any) -> tuple[PlanRecipeInstance, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PlannerOutputError("recipe_instances must be an array")
    try:
        return tuple(PlanRecipeInstance.model_validate(item) for item in raw)
    except ValidationError as exc:
        raise PlannerOutputError(f"invalid recipe instance: {exc}") from exc


def _optional_bool(raw: Any, *, owner: str) -> bool:
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise PlannerOutputError(f"{owner} must be a boolean")
    return raw


def _resolution_from_payload(raw: Any) -> NodeResolution | None:
    if raw is None:
        return None
    try:
        return NodeResolution(raw)
    except ValueError as exc:
        allowed = "|".join(item.value for item in NodeResolution)
        raise PlannerOutputError(
            f"planner delta resolution must be one of {allowed}"
        ) from exc


def task_list_from_payload(
    raw: Any,
    *,
    goal: GoalSpec,
) -> tuple[PlanTaskSpec, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PlannerOutputError("planner task list fields must be arrays")
    return tuple(task_from_payload(item, goal=goal) for item in raw)


def task_from_payload(raw: Any, *, goal: GoalSpec) -> PlanTaskSpec:
    if isinstance(raw, dict) and (raw.get("team") is not None or raw.get("execution_mode") == "team"):
        raise PlannerOutputError("main assignments cannot contain a nested TEAM; use an explicit user recipe")
    if not isinstance(raw, dict):
        raise PlannerOutputError("planner tasks must be JSON objects")
    key = _optional_string(raw.get("key"), owner="planner task key").strip()
    if not key:
        raise PlannerOutputError("planner task key must not be empty")
    tools = string_tuple(raw.get("tools"))
    if "contract" in raw:
        raise PlannerOutputError(
            "planner task contract must use advertised typed task fields, not a nested contract"
        )
    objective = _optional_string(raw.get("objective"), owner=f"task {key!r} objective")
    acceptance_criteria = string_tuple(raw.get("acceptance_criteria"))
    expected_artifacts = string_tuple(raw.get("expected_artifacts"))
    negative_cases = string_tuple(raw.get("negative_cases"))
    verifier_refs = string_tuple(raw.get("verifier_refs"))
    config = raw.get("config")
    if config is not None and not isinstance(config, dict):
        raise PlannerOutputError(f"task {key!r} config must be an object")
    agent = agent_from_payload(raw.get("agent"), task_key=key)
    team = team_from_payload(raw.get("team"), task_key=key)
    role = _required_string(raw.get("role"), owner=f"task {key!r} role")
    description = _optional_string(
        raw.get("description"), owner=f"task {key!r} description"
    )
    requires = string_tuple(raw.get("requires"))
    execution_mode = _execution_mode(raw.get("execution_mode"), task_key=key)
    goal_quality_target = _strict_bool(
        raw.get("goal_quality_target", False),
        owner=f"task {key!r} goal_quality_target",
    )
    try:
        return PlanTaskSpec(
            key=key,
            role=role,
            description=description,
            agent=agent,
            team=team,
            requires=requires,
            contract=TaskContract(
                objective=objective,
                acceptance_criteria=acceptance_criteria,
                expected_artifacts=expected_artifacts,
                negative_cases=negative_cases,
                verifier_refs=verifier_refs,
            ),
            tools=tools,
            execution_mode=execution_mode,
            goal_quality_target=goal_quality_target,
            config=dict(config) if isinstance(config, dict) else {},
        )
    except ValidationError as exc:
        raise PlannerOutputError(f"task {key!r} is invalid: {exc}") from exc


def agent_from_payload(raw: Any, *, task_key: str) -> AgentSpec | None:
    if raw is None:
        return None
    try:
        return AgentSpec.model_validate_json(json.dumps(raw), strict=True)
    except ValidationError as exc:
        raise PlannerOutputError(
            f"task {task_key!r} has invalid agent spec: {exc}"
        ) from exc


def team_from_payload(raw: Any, *, task_key: str) -> TeamSpec | None:
    """Project a model-emitted team, requiring an explicit collaboration protocol.

    ``CollaborationProtocol`` carries field defaults for user-declared recipes
    and the public API; a planner (model) output is not allowed to lean on them
    (PLAN-20260809-001 WP1 group A; the orchestration mode is stated, never
    inferred, ADR-0013). The protocol object and each of its semantic axes must
    be stated, otherwise the plan is not executable and the output is refused
    with a precise reason.
    """

    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise PlannerOutputError(f"task {task_key!r} team must be an object")
    _require_explicit_protocol(raw.get("protocol"), task_key=task_key)
    try:
        return TeamSpec.model_validate_json(json.dumps(raw), strict=True)
    except ValidationError as exc:
        raise PlannerOutputError(
            f"task {task_key!r} has invalid team spec: {exc}"
        ) from exc


_REQUIRED_PROTOCOL_FIELDS = ("orchestration", "mode", "topology", "aggregation", "arbitration")


def _require_explicit_protocol(raw: Any, *, task_key: str) -> None:
    if raw is None:
        raise PlannerOutputError(
            f"task {task_key!r} team is missing protocol; a planner team must declare "
            "protocol.orchestration, mode, topology, aggregation and arbitration explicitly"
        )
    if not isinstance(raw, dict):
        raise PlannerOutputError(f"task {task_key!r} team protocol must be an object")
    missing = [field for field in _REQUIRED_PROTOCOL_FIELDS if raw.get(field) is None]
    if missing:
        raise PlannerOutputError(
            f"task {task_key!r} team protocol is missing explicit field(s): {missing}"
        )


def string_tuple(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, list | tuple):
        values: list[str] = []
        for index, item in enumerate(raw):
            if not isinstance(item, str):
                raise PlannerOutputError(f"planner list item {index} must be a string")
            values.append(item)
        return tuple(values)
    raise PlannerOutputError("planner list fields must be strings or arrays")


def _execution_mode(raw: Any, *, task_key: str) -> NodeExecutionMode:
    valid = "|".join(mode.value for mode in NodeExecutionMode)
    if raw is None:
        raise PlannerOutputError(
            f"task {task_key!r} is missing execution_mode; expected one of {valid}"
        )
    if not isinstance(raw, str):
        raise PlannerOutputError(f"task {task_key!r} execution_mode must be a string")
    try:
        return NodeExecutionMode(raw)
    except ValueError as exc:
        raise PlannerOutputError(
            f"task {task_key!r} execution_mode {raw!r} is invalid; expected {valid}"
        ) from exc


def _strict_bool(raw: Any, *, owner: str) -> bool:
    if not isinstance(raw, bool):
        raise PlannerOutputError(f"{owner} must be a boolean")
    return raw


def _required_string(raw: Any, *, owner: str) -> str:
    """A model-output field that must be stated: absent or blank is not defaulted."""

    if raw is None:
        raise PlannerOutputError(f"{owner} is required")
    if not isinstance(raw, str):
        raise PlannerOutputError(f"{owner} must be a string")
    text = raw.strip()
    if not text:
        raise PlannerOutputError(f"{owner} must not be empty")
    return text


def _optional_string(raw: Any, *, owner: str) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise PlannerOutputError(f"{owner} must be a string")
    return raw
