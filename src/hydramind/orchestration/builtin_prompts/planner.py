"""Built-in prompt templates for model-backed goal planning."""

from __future__ import annotations

import json
from collections.abc import Iterable
from enum import StrEnum
from typing import Any, get_args

from hydramind.mas.capability import (
    EXECUTED_AGGREGATIONS,
    EXECUTED_ARBITRATIONS,
    EXECUTED_MODE_TOPOLOGY_PAIRS,
    EXECUTED_MODES,
    EXECUTED_TOPOLOGIES,
)
from hydramind.mas.contracts import OrchestrationMode
from hydramind.orchestration.goal_repair import DecisionRequest, ReplanNodeFacts
from hydramind.orchestration.memory_context import MemoryContext
from hydramind.orchestration.planning_contracts import (
    ExecutionPlan,
    GoalSpec,
    NodeExecutionMode,
)
from hydramind.orchestration.planning_payloads import (
    truncate_planner_response as _truncate_planner_response,
)


def _advertised(values: Iterable[StrEnum]) -> str:
    """Render an executed-capability set as a ``a|b`` choice string for the prompt.

    Derives the advertised collaboration envelope from the single
    ``hydramind.mas.capability.EXECUTED_*`` source of truth so the planner prompt
    can never advertise a value the runtime does not actually execute (DEV-27).
    """

    return "|".join(sorted(value.value for value in values))


def _advertised_protocol_pairs() -> str:
    """Render executed mode/topology pairs as ``mode/topology`` choices."""

    return "|".join(
        sorted(
            f"{mode.value}/{topology.value}"
            for mode, topology in EXECUTED_MODE_TOPOLOGY_PAIRS
        )
    )


_SUPPORTED_PROTOCOL_PAIRS = _advertised_protocol_pairs()
_ORCHESTRATION_MODES = "|".join(sorted(get_args(OrchestrationMode)))

PLANNER_SYSTEM = (
    "You are the HydraMind session orchestrator. Plan or revise goal execution. "
    "Return only a JSON object. "
    "Use only tools listed by the user. Use task keys that are stable, lowercase, "
    "and dependency-safe. Leave expected_artifacts empty unless the goal explicitly "
    "requires a file or artifact output. When the goal includes a quality_contract, "
    "mark exactly one artifact-producing task with goal_quality_target=true; never "
    "choose a target by task order. Treat required_tools as mandatory: assign "
    "each required tool to executable task work, and when feedback names a missing "
    "required tool, add or update task work for that tool without repeating completed "
    "required tools unless feedback asks for a retry. When emitting a team protocol, "
    "autonomous orchestration requires mode=team, topology=broadcast and aggregation="
    "coordinator_summary (the session orchestrator assigns one member at a time and "
    "concludes; members are leaf executors); coordinator_summary requires "
    "orchestration=autonomous. Every task must state role and execution_mode, "
    "and every team must state protocol.orchestration, mode, topology, aggregation "
    "and arbitration explicitly; omitted fields are not defaulted and make the plan "
    "unexecutable. "
    "When revising, an empty delta means no change and never completes the session; "
    "set complete=true only when every task is completed and nothing else is needed, "
    "and list in result_nodes the key of every task whose output is the session result. "
    "When decision.resolution_required_for names a failed task, set resolution to "
    "redo (run it again, optionally updated), replace (remove it and add replacement "
    "work), accept (keep its output as done) or fail_session. An accept must list in "
    "accepted_checks the check_id of every failed delivery check in that task's "
    "node_facts gate_checks, and nothing else. "
    f"Supported orchestration modes: {_ORCHESTRATION_MODES}. "
    f"Supported mode/topology pairs: {_SUPPORTED_PROTOCOL_PAIRS}."
)

_INITIAL_PLAN_RESPONSE_SHAPE: dict[str, Any] = {
    "name": "string",
    "rationale": "string",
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
            "team": {
                "id": "stable_team_id",
                "members": [
                    {
                        "id": "stable_member_id",
                        "role": "member_role",
                        "description": "string",
                        "tools": ["tool.name"],
                    }
                ],
                "protocol": {
                    "orchestration": _ORCHESTRATION_MODES,
                    "mode": _advertised(EXECUTED_MODES),
                    "topology": _advertised(EXECUTED_TOPOLOGIES),
                    "aggregation": _advertised(EXECUTED_AGGREGATIONS),
                    "arbitration": _advertised(EXECUTED_ARBITRATIONS),
                },
            },
            "requires": ["prior_task_key"],
            "tools": ["tool.name"],
            "execution_mode": _advertised(NodeExecutionMode),
            "goal_quality_target": False,
            "acceptance_criteria": ["criterion"],
            "expected_artifacts": ["artifact/path"],
            "negative_cases": ["case"],
            "verifier_refs": ["verifier"],
            "config": {},
        }
    ],
}

_PLAN_DELTA_RESPONSE_SHAPE: dict[str, Any] = {
    "rationale": "string",
    "feedback_refs": ["feedback item or evidence ref"],
    "add_tasks": [],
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


def render_planner_json_repair_prompt(
    original_prompt: str,
    invalid_response: str,
    reason: str | None = None,
) -> str:
    return json.dumps(
        {
            "request": "planner_json_repair",
            "instruction": (
                "Convert the invalid orchestrator response into one valid JSON "
                "object that satisfies original_request.required_response_shape. "
                "Return only the JSON object."
            ),
            "original_request": json.loads(original_prompt),
            "invalid_response": _truncate_planner_response(invalid_response),
            "validation_error": reason,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


__all__ = [
    "PLANNER_SYSTEM",
    "render_initial_plan_prompt",
    "render_planner_json_repair_prompt",
    "render_revise_plan_prompt",
]
