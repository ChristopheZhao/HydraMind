"""New execution authority; historical protocol interpretation stays separate."""

from __future__ import annotations

import json

from hydramind.control.models import RuntimeSession, WorkflowBlueprint, WorkflowNodeSpec
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.mas import TeamSpec


def validate_node_execution_authority(
    node: WorkflowNodeSpec, orchestration: SessionOrchestration,
) -> None:
    raw = node.config.get("mas_team")
    if raw is None:
        if node.config.get("execution_mode") == "team":
            raise WorkflowAdmissionError("team execution requires its admitted team contract")
        return
    if orchestration is SessionOrchestration.AUTONOMOUS:
        raise WorkflowAdmissionError(
            "autonomous assignments must be single-agent tasks or explicit recipe expansions"
        )
    try:
        team = TeamSpec.model_validate_json(json.dumps(raw), strict=True)
    except (TypeError, ValueError) as exc:
        raise WorkflowAdmissionError(f"invalid executable team contract: {exc}") from exc
    if team.protocol.orchestration != "declared":
        raise WorkflowAdmissionError(
            "autonomous TEAM execution is retired; coordination belongs to the session main"
        )


def validate_workflow_execution_authority(
    blueprint: WorkflowBlueprint, orchestration: SessionOrchestration,
) -> None:
    if orchestration is SessionOrchestration.AUTONOMOUS and blueprint.result_nodes is not None:
        raise WorkflowAdmissionError(
            "autonomous workflow blueprints must not declare result_nodes"
        )
    for node in blueprint.nodes:
        validate_node_execution_authority(node, orchestration)


def require_node_execution_authority(session: RuntimeSession, node_key: str) -> None:
    validate_node_execution_authority(
        session.workflow_blueprint.node_spec(node_key), session.orchestration,
    )
