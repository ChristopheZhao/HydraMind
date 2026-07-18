"""Goal session plan-state adapter."""

from __future__ import annotations

from typing import Any

from hydramind.control import ControlPlane, GoalWorkflowRevision, RuntimeSession
from hydramind.control.workflow_contract import (
    CONTROL_OWNED_PLAN_METADATA_KEYS,
)
from hydramind.orchestration.planning import (
    ExecutionPlan,
    PlanDelta,
)
from hydramind.orchestration.planning_contracts import (
    admit_goal_plan,
    recover_goal_execution_plan,
)


class GoalSessionState:
    """Owns goal-session metadata and plan revision persistence mechanics."""

    def __init__(self, control: ControlPlane) -> None:
        self._control = control

    def session_metadata(
        self,
        plan: ExecutionPlan,
        *,
        metadata: dict[str, object] | None = None,
        runtime_overrides: dict[str, Any] | None = None,
    ) -> dict[str, object]:
        plan = admit_goal_plan(plan)
        if metadata:
            reserved = sorted(
                CONTROL_OWNED_PLAN_METADATA_KEYS.intersection(metadata)
            )
            if reserved:
                raise ValueError(
                    "goal session metadata cannot override reserved "
                    f"projection field(s): {reserved}"
                )
        session_metadata: dict[str, object] = {}
        if metadata:
            session_metadata.update(metadata)
        if runtime_overrides:
            existing = session_metadata.get("runtime_overrides")
            merged: dict[str, Any] = {}
            if isinstance(existing, dict):
                merged.update(existing)
            merged.update(runtime_overrides)
            session_metadata["runtime_overrides"] = merged
        return session_metadata

    async def create_session(
        self,
        plan: ExecutionPlan,
        *,
        input_payload: dict[str, object] | None = None,
        metadata: dict[str, object] | None = None,
        runtime_overrides: dict[str, Any] | None = None,
    ) -> RuntimeSession:
        admitted = admit_goal_plan(plan)
        session_metadata = self.session_metadata(
            admitted,
            metadata=metadata,
            runtime_overrides=runtime_overrides,
        )
        return await self._control.create_goal_session(
            admitted.to_goal_workflow_proposal(),
            input_payload=input_payload,
            metadata=session_metadata,
        )

    async def plan_for_session(self, session_id: str) -> ExecutionPlan:
        session = await self._control.service.get_session(session_id)
        return self._admitted_plan_projection(session)

    async def apply_plan_delta(
        self,
        session_id: str,
        delta: PlanDelta,
    ) -> ExecutionPlan:
        session = await self._control.service.get_session(session_id)
        current = self._admitted_plan_projection(session)
        updated = current.apply_delta(delta)
        await self._control.apply_goal_workflow_revision(
            session_id,
            GoalWorkflowRevision(
                expected_base_digest=session.workflow_digest,
                proposal=updated.to_goal_workflow_proposal(),
                reason=delta.rationale,
                feedback_refs=delta.feedback_refs,
            ),
        )
        return updated

    @staticmethod
    def _admitted_plan_projection(session: RuntimeSession) -> ExecutionPlan:
        try:
            return recover_goal_execution_plan(session)
        except ValueError as exc:
            raise RuntimeError(
                f"session {session.id} authoritative goal workflow is invalid: {exc}"
            ) from exc


__all__ = ["GoalSessionState"]
