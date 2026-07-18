"""Shared explicit assembly for goal-capable control tests."""

from __future__ import annotations

from hydramind.control import InMemorySessionStore, SessionService, SessionStore
from hydramind.observability import Emitter
from hydramind.orchestration.planning_contracts import (
    validate_goal_workflow_proposal,
)


def goal_session_service(
    store: SessionStore | None = None,
    *,
    emitter: Emitter | None = None,
) -> SessionService:
    return SessionService(
        store or InMemorySessionStore(),
        emitter=emitter,
        goal_workflow_admission=validate_goal_workflow_proposal,
    )


__all__ = ["goal_session_service"]
