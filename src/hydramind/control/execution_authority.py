"""New execution authority on the unified session substrate (M3-RETIRE)."""

from __future__ import annotations

from hydramind.control.models import RuntimeSession, WorkflowBlueprint, WorkflowNodeSpec
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError


def validate_node_execution_authority(
    node: WorkflowNodeSpec, orchestration: SessionOrchestration,
) -> None:
    del orchestration
    if "mas_team" in node.config or node.config.get("execution_mode") == "team":
        raise WorkflowAdmissionError(
            "TEAM execution is retired; express multi-agent workflows as explicit DAG leaves "
            "or user-declared recipes"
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
