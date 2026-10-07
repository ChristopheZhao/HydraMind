"""Goal session plan-state adapter."""

from __future__ import annotations

from hydramind.control import (
    ControlPlane,
    EffectiveExecutionProfile,
    RuntimeSession,
    SessionOrchestration,
)
from hydramind.control.workflow_contract import (
    CONTROL_OWNED_PLAN_METADATA_KEYS,
    WorkflowAdmissionError,
)
from hydramind.orchestration.planning import ExecutionPlan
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
    ) -> dict[str, object]:
        plan = admit_goal_plan(plan)
        if metadata:
            reserved = sorted(
                CONTROL_OWNED_PLAN_METADATA_KEYS.intersection(metadata)
            )
            if "runtime_overrides" in metadata:
                reserved.append("runtime_overrides")
            if reserved:
                raise ValueError(
                    "goal session metadata cannot override reserved "
                    f"projection field(s): {reserved}"
                )
        session_metadata: dict[str, object] = {}
        if metadata:
            session_metadata.update(metadata)
        return session_metadata

    async def create_session(
        self,
        plan: ExecutionPlan,
        *,
        input_payload: dict[str, object] | None = None,
        orchestration: SessionOrchestration,
        metadata: dict[str, object] | None = None,
        effective_execution_profile: EffectiveExecutionProfile,
    ) -> RuntimeSession:
        admitted = admit_goal_plan(plan)
        session_metadata = self.session_metadata(
            admitted,
            metadata=metadata,
        )
        return await self._control.create_goal_session(
            admitted.to_goal_workflow_proposal(),
            orchestration=orchestration,
            input_payload=input_payload,
            metadata=session_metadata,
            effective_execution_profile=effective_execution_profile,
        )

    async def plan_for_session(self, session_id: str) -> ExecutionPlan:
        session = await self._control.service.get_session(session_id)
        return self.plan_from_session(session)

    def plan_from_session(self, session: RuntimeSession) -> ExecutionPlan:
        """Project one already-read authoritative session into an execution plan."""

        return self._admitted_plan_projection(session)

    @staticmethod
    def _admitted_plan_projection(session: RuntimeSession) -> ExecutionPlan:
        try:
            return recover_goal_execution_plan(session)
        except (ValueError, WorkflowAdmissionError) as exc:
            raise RuntimeError(
                f"session {session.id} authoritative goal workflow is invalid: {exc}"
            ) from exc


__all__ = ["GoalSessionState"]
