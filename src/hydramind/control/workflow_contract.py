"""Canonical workflow proposal validation shared by every Control admission."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Protocol, TypeVar

from hydramind.control.gate_contracts import GatePolicyMode
from hydramind.control.models import (
    GoalArtifactQualityContract,
    GoalWorkflowProposal,
    TaskContract,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.verifier_contracts import (
    implemented_verifier_refs,
    required_verifier_refs,
    task_contract_has_verification_obligation,
)
from hydramind.mas import AgentSpec, TeamSpec, require_executed_team

_ModelT = TypeVar("_ModelT", AgentSpec, TeamSpec)


class WorkflowAdmissionError(Exception):
    """A declared workflow or contract is inadmissible; nothing was written.

    A typed refusal (ADR-0015 D6): callers catch this type, never a bare
    ``ValueError``, so a defect in admission code still propagates.
    """


class GoalWorkflowAdmission(Protocol):
    """Control-edge validator for an opaque goal/workflow commit unit."""

    def __call__(self, proposal: GoalWorkflowProposal) -> None: ...


class NodeExecutionMode(StrEnum):
    """Typed execution mode carried by a workflow node contract."""

    DIRECT = "direct"
    SUBAGENT = "subagent"
    TEAM = "team"


RESERVED_NODE_CONFIG_FIELDS = frozenset(
    {
        "mas_agent",
        "mas_team",
        "tools",
        "execution_mode",
        "task_contract",
        "gate_policy",
    }
)
CONTROL_OWNED_PLAN_METADATA_KEYS = frozenset(
    {"goal", "execution_plan", "goal_plan_annotations"}
)


def workflow_blueprint_digest(blueprint: WorkflowBlueprint) -> str:
    """Return the stable identity of one fully typed workflow blueprint."""

    payload = json.dumps(
        blueprint.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def declared_result_nodes(blueprint: WorkflowBlueprint) -> tuple[str, ...]:
    """Return the admitted result node keys for a root DECLARED workflow.

    Explicitly admitted ``blueprint.result_nodes`` override the default DAG sinks;
    omission preserves blueprint-ordered sinks.
    """

    if blueprint.result_nodes is not None:
        return blueprint.result_nodes
    required = {key for spec in blueprint.nodes for key in spec.requires}
    return tuple(spec.key for spec in blueprint.nodes if spec.key not in required)


def validate_workflow_blueprint(blueprint: WorkflowBlueprint) -> None:
    """Reject an invalid workflow proposal without inventing missing semantics."""

    if not blueprint.name.strip():
        raise WorkflowAdmissionError("workflow name must not be empty")
    if not blueprint.version.strip():
        raise WorkflowAdmissionError("workflow version must not be empty")

    keys: set[str] = set()
    for node in blueprint.nodes:
        if not node.key.strip():
            raise WorkflowAdmissionError("workflow node key must not be empty")
        if not node.role.strip():
            raise WorkflowAdmissionError(f"workflow node {node.key!r} role must not be empty")
        if node.key in keys:
            raise WorkflowAdmissionError(f"duplicate workflow node key {node.key!r}")
        keys.add(node.key)
        _validate_node_config(node)

    dependencies: dict[str, tuple[str, ...]] = {}
    for node in blueprint.nodes:
        if len(set(node.requires)) != len(node.requires):
            raise WorkflowAdmissionError(f"node {node.key!r} requires duplicate node keys")
        missing = [key for key in node.requires if key not in keys]
        if missing:
            raise WorkflowAdmissionError(f"node {node.key!r} requires unknown node(s): {missing}")
        dependencies[node.key] = node.requires
    _reject_cycle(dependencies)
    if blueprint.result_nodes is not None:
        results = _string_sequence(blueprint.result_nodes, owner="workflow result_nodes")
        if keys and not results:
            raise WorkflowAdmissionError("workflow result_nodes must not be empty")
        if not keys and results:
            raise WorkflowAdmissionError("empty workflow cannot declare result_nodes")
        unknown = [key for key in results if key not in keys]
        if unknown:
            raise WorkflowAdmissionError(
                f"workflow result_nodes contains unknown node(s): {unknown}"
            )


def _validate_node_config(node: WorkflowNodeSpec) -> None:
    config = node.config
    raw_mode = config.get("execution_mode", NodeExecutionMode.DIRECT.value)
    if not isinstance(raw_mode, str):
        raise WorkflowAdmissionError(f"node {node.key!r} execution_mode must be a string")
    try:
        mode = NodeExecutionMode(raw_mode)
    except ValueError as exc:
        valid = "|".join(item.value for item in NodeExecutionMode)
        raise WorkflowAdmissionError(
            f"node {node.key!r} execution_mode {raw_mode!r} is invalid; expected {valid}"
        ) from exc

    tools = _string_sequence(config.get("tools"), owner=f"node {node.key!r} tools")
    agent = _model_from_config(config, "mas_agent", AgentSpec, node.key)
    team = _model_from_config(config, "mas_team", TeamSpec, node.key)
    if agent is not None and team is not None:
        raise WorkflowAdmissionError(f"node {node.key!r} cannot declare both mas_agent and mas_team")
    if team is not None:
        require_executed_team(team)
        if mode is not NodeExecutionMode.TEAM:
            raise WorkflowAdmissionError(f"node {node.key!r} mas_team requires execution_mode='team'")
        _require_tools_within_node(team.declared_tools(), tools, owner=f"team {team.id!r}")
    elif mode is NodeExecutionMode.TEAM:
        raise WorkflowAdmissionError(f"node {node.key!r} execution_mode='team' requires mas_team")
    if agent is not None:
        if agent.role != node.role:
            raise WorkflowAdmissionError(f"agent {agent.id!r} role must match node {node.key!r} role")
        _require_tools_within_node(agent.tools, tools, owner=f"agent {agent.id!r}")

    raw_contract = config.get("task_contract")
    if raw_contract is not None:
        if not isinstance(raw_contract, dict):
            raise WorkflowAdmissionError(f"node {node.key!r} task_contract must be an object")
        _validate_task_contract_payload(raw_contract, node_key=node.key)
        try:
            contract = TaskContract.model_validate_json(
                json.dumps(raw_contract, ensure_ascii=False), strict=True
            )
        except (TypeError, ValueError) as exc:
            raise WorkflowAdmissionError(
                f"node {node.key!r} has invalid task_contract: {exc}"
            ) from exc
        _validate_task_proof_capability(contract)
        if (
            task_contract_has_verification_obligation(contract)
            and node.gate_policy is not None
            and node.gate_policy.mode is GatePolicyMode.NO_GATE_REQUIRED
        ):
            raise WorkflowAdmissionError(
                f"node {node.key!r} cannot declare NO_GATE_REQUIRED while its "
                "TaskContract contains verification obligations"
            )


def _validate_task_proof_capability(contract: TaskContract) -> None:
    missing = required_verifier_refs(contract) - implemented_verifier_refs(contract)
    if missing:
        raise WorkflowAdmissionError(
            f"unsupported mandatory proof obligation(s); no active producer: {sorted(missing)}"
        )


def validate_quality_proof_capability(quality: GoalArtifactQualityContract) -> None:
    """Refuse a user-declared quality obligation no producer can prove.

    Checked at goal admission, before any model call, so a declaration error is
    never mistaken for invalid model output.
    """

    # The goal quality target always owns an artifact; only obligations that
    # stay unproducible with one are a declaration error.
    _validate_task_proof_capability(
        TaskContract(expected_artifacts=("goal-quality-target",), quality_contract=quality)
    )


def _model_from_config(
    config: dict[str, Any],
    field: str,
    model: type[_ModelT],
    node_key: str,
) -> _ModelT | None:
    raw = config.get(field)
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise WorkflowAdmissionError(f"node {node_key!r} {field} must be an object")
    try:
        return model.model_validate_json(
            json.dumps(raw, ensure_ascii=False), strict=True
        )
    except (TypeError, ValueError) as exc:
        raise WorkflowAdmissionError(f"node {node_key!r} has invalid {field}: {exc}") from exc


def _string_sequence(raw: Any, *, owner: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise WorkflowAdmissionError(f"{owner} must be an array of strings")
    values: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise WorkflowAdmissionError(f"{owner}[{index}] must be a string")
        if not item.strip():
            raise WorkflowAdmissionError(f"{owner}[{index}] must not be empty")
        if item in values:
            raise WorkflowAdmissionError(f"{owner} must not contain duplicate value {item!r}")
        values.append(item)
    return tuple(values)


def _require_tools_within_node(
    declared: tuple[str, ...],
    node_tools: tuple[str, ...],
    *,
    owner: str,
) -> None:
    unknown = sorted(set(declared).difference(node_tools))
    if unknown:
        raise WorkflowAdmissionError(f"{owner} declares tool(s) outside node tools: {unknown}")


def _validate_task_contract_payload(raw: dict[str, Any], *, node_key: str) -> None:
    if "objective" in raw and not isinstance(raw["objective"], str):
        raise WorkflowAdmissionError(f"node {node_key!r} task_contract.objective must be a string")
    for field in (
        "acceptance_criteria",
        "expected_artifacts",
        "negative_cases",
        "verifier_refs",
    ):
        _string_sequence(
            raw.get(field), owner=f"node {node_key!r} task_contract.{field}"
        )
    if "metadata" in raw and not isinstance(raw["metadata"], dict):
        raise WorkflowAdmissionError(f"node {node_key!r} task_contract.metadata must be an object")
    quality = raw.get("quality_contract")
    if quality is not None:
        if not isinstance(quality, dict):
            raise WorkflowAdmissionError(
                f"node {node_key!r} task_contract.quality_contract must be an object"
            )
        _string_sequence(
            quality.get("required_sections"),
            owner=(
                f"node {node_key!r} task_contract.quality_contract.required_sections"
            ),
        )


def _reject_cycle(dependencies: dict[str, tuple[str, ...]]) -> None:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise WorkflowAdmissionError(f"workflow dependency cycle detected at node {key!r}")
        if key in visited:
            return
        visiting.add(key)
        for dependency in dependencies[key]:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in dependencies:
        visit(key)


__all__ = [
    "CONTROL_OWNED_PLAN_METADATA_KEYS",
    "RESERVED_NODE_CONFIG_FIELDS",
    "GoalWorkflowAdmission",
    "NodeExecutionMode",
    "WorkflowAdmissionError",
    "declared_result_nodes",
    "validate_quality_proof_capability",
    "validate_workflow_blueprint",
    "workflow_blueprint_digest",
]
