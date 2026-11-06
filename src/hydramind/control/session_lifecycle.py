"""Session lifecycle mutation helpers for ``SessionService``."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import hydramind.control.interaction_turn_lease as turn_lease_bookkeeping
import hydramind.control.session_execution as execution_bookkeeping
from hydramind.control.models import (
    EffectiveExecutionProfile,
    NodeState,
    RecipeInstanceBinding,
    RuntimeSession,
    WorkflowBlueprint,
)
from hydramind.control.states import (
    SessionOrchestration,
    SessionStatus,
    is_valid_session_transition,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest

InvalidTransition = Callable[[str], None]

_TERMINAL_SESSION_STATUSES = {
    SessionStatus.COMPLETED,
    SessionStatus.FAILED,
    SessionStatus.CANCELLED,
}


def create_runtime_session(
    blueprint: WorkflowBlueprint,
    *,
    orchestration: SessionOrchestration,
    assignment_id: str,
    input_payload: dict[str, Any] | None,
    metadata: dict[str, Any] | None,
    effective_execution_profile: EffectiveExecutionProfile | None = None,
    goal: dict[str, Any] | None = None,
    goal_plan_annotations: dict[str, Any] | None = None,
    recipe_instances: tuple[RecipeInstanceBinding, ...] = (),
) -> RuntimeSession:
    nodes = {node.key: NodeState(key=node.key, assignment_id=assignment_id)
             for node in blueprint.nodes}
    return RuntimeSession(
        orchestration=orchestration,
        workflow_name=blueprint.name,
        workflow_version=blueprint.version,
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        effective_execution_profile=effective_execution_profile,
        goal=goal,
        goal_plan_annotations=goal_plan_annotations or {},
        recipe_instances=recipe_instances,
        nodes=nodes,
        input_payload=input_payload or {},
        metadata=metadata or {},
    )


def update_session_metadata(
    session: RuntimeSession,
    metadata: dict[str, Any],
    *,
    merge: bool,
    now: datetime,
) -> None:
    session.metadata = (
        {**session.metadata, **metadata}
        if merge
        else dict(metadata)
    )
    session.updated_at = now


def transition_session(
    session: RuntimeSession,
    to_: SessionStatus,
    *,
    now: datetime,
    invalid_transition: InvalidTransition,
) -> None:
    if not is_valid_session_transition(session.status, to_):
        invalid_transition(
            f"session {session.id}: cannot move {session.status} → {to_}"
        )
    session.status = to_
    session.updated_at = now
    if to_ in _TERMINAL_SESSION_STATUSES:
        execution_bookkeeping.clear_session_execution_leases(session)
    if to_ is SessionStatus.CANCELLED:
        turn_lease_bookkeeping.clear_session_turn_leases(session, now=now)


__all__ = [
    "create_runtime_session",
    "transition_session",
    "update_session_metadata",
]
