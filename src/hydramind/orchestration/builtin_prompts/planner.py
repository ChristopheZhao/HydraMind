"""Built-in prompt templates for model-backed goal planning."""

from __future__ import annotations

import json
from typing import Any

from hydramind.orchestration.goal_repair import DecisionRequest, ReplanNodeFacts
from hydramind.orchestration.memory_context import MemoryContext
from hydramind.orchestration.planning_contracts import (
    ExecutionPlan,
    GoalSpec,
)

PLANNER_SYSTEM = (
    "You are the HydraMind session orchestrator. Plan or revise goal execution. "
    "Your whole reply must be exactly one JSON object, optionally wrapped in a "
    "single ```json fenced block; a reply with any other text is refused, not repaired. "
    "Use only tools listed by the user. Use task keys that are stable, lowercase, "
    "and dependency-safe. Leave expected_artifacts empty unless the goal explicitly "
    "requires a file or artifact output. When the goal includes a quality_contract, "
    "mark exactly one artifact-producing task with goal_quality_target=true; never "
    "choose a target by task order. Treat required_tools as mandatory: assign "
    "each required tool to executable task work, and when feedback names a missing "
    "required tool, add or update task work for that tool without repeating completed "
    "required tools unless feedback asks for a retry. Each task is a single-agent "
    "assignment using execution_mode direct or subagent. To run a user recipe, "
    "choose an explicit recipe_instances reference; never emit a nested team. "
    "Every task must state role and execution_mode explicitly. "
    "When revising, an empty delta means no change and never completes the session; "
    "set complete=true only when every task is completed and nothing else is needed, "
    "and list in result_nodes the key of every task whose output is the session result. "
    "When decision.resolution_required_for names a failed task, set resolution to "
    "redo (run it again, optionally updated), replace (remove it and add replacement "
    "work), accept (keep its output as done; never when decision.trigger is "
    "execution_failed, which has no output to accept) or fail_session. An accept must list in "
    "accepted_checks the check_id of every failed delivery check in that task's "
    "node_facts gate_checks, and nothing else. "
)

_INITIAL_PLAN_RESPONSE_SHAPE: dict[str, Any] = {
    "name": "string",
    "rationale": "string",
    "recipe_instances": [{"recipe_name": "user recipe name", "instance_id": "namespace without slash",
                          "entry_requires": {"local_entry_key": ["external_task_key"]}}],
    "tasks": [
        {
            "key": "string",
            "role": "planner|researcher|executor|reviewer|writer",
            "description": "string",
            "agent": {
                "id": "stable_agent_id",
                "role": "agent_role",
                "description": "string",
                "tools": ["tool.name"],
            },
            "requires": ["prior_task_key"],
            "tools": ["tool.name"],
            "execution_mode": "direct|subagent",
            "goal_quality_target": False,
            "expected_artifacts": ["artifact/path"],
            "config": {},
        }
    ],
}

_PLAN_DELTA_RESPONSE_SHAPE: dict[str, Any] = {
    "rationale": "string",
    "feedback_refs": ["feedback item or evidence ref"],
    "add_tasks": [],
    "add_recipe_instances": [],
    "cancel_recipe_instances": [],
    "update_tasks": [],
    "remove_task_keys": [],
    "complete": "boolean; true only when every task is done and no plan change is made",
    "result_nodes": ["task key whose output is the session result; required with complete"],
    "resolution": (
        "redo|replace|accept|fail_session; required exactly when "
        "decision.resolution_required_for names a failed task, omitted otherwise"
    ),
    "accepted_checks": ["check_id of each failed delivery check; only with accept"],
}


def render_initial_plan_prompt(
    goal: GoalSpec,
    *,
    memory_context: MemoryContext | None = None,
) -> str:
    payload: dict[str, Any] = {
        "request": "initial_plan",
        "goal": goal.model_dump(mode="json"),
        "required_response_shape": _INITIAL_PLAN_RESPONSE_SHAPE,
    }
    if memory_context is not None:
        payload["memory_context"] = memory_context.as_prompt_payload()
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def render_revise_plan_prompt(
    goal: GoalSpec,
    current_plan: ExecutionPlan,
    feedback: tuple[str, ...],
    *,
    memory_context: MemoryContext | None = None,
    node_facts: tuple[ReplanNodeFacts, ...] = (),
    decision: DecisionRequest | None = None,
) -> str:
    payload: dict[str, Any] = {
        "request": "revise_plan",
        "goal": goal.model_dump(mode="json"),
        "current_plan": current_plan.model_dump(mode="json"),
        "feedback": list(feedback),
        "required_response_shape": _PLAN_DELTA_RESPONSE_SHAPE,
    }
    if node_facts:
        payload["node_facts"] = [item.model_dump(mode="json") for item in node_facts]
    if decision is not None:
        payload["decision"] = decision.model_dump(mode="json")
    if memory_context is not None:
        payload["memory_context"] = memory_context.as_prompt_payload()
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


__all__ = [
    "PLANNER_SYSTEM",
    "render_initial_plan_prompt",
    "render_revise_plan_prompt",
]
