"""Collaboration execution helpers for native MAS team interactions."""

from __future__ import annotations

from hydramind.harness.base import (
    ModelHint,
)
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.collaboration_contracts import (
    CollaborationExecutionRequest,
    CollaborationInvocationResult,
    InteractionLogRecorderFn,
    ToolContextFactoryFn,
    ToolRoundExecutorFn,
    TraceEmitterFn,
)
from hydramind.orchestration.collaboration_team import NativeTeamExecutor

__all__ = [
    "CollaborationExecutionRequest",
    "CollaborationExecutor",
    "ToolContextFactoryFn",
    "ToolRoundExecutorFn",
    "TraceEmitterFn",
]


class CollaborationExecutor:
    """Coordinate native team turns through the selected child Harness.

    The executor never mutates ``RuntimeSession`` or evaluates gates. Child
    occurrence facts and outcome commits cross the Control boundary through the
    shared execution runtime.
    """

    def __init__(
        self,
        *,
        execution: AgentExecutionRuntime,
        model_hint: ModelHint,
        emit_trace: TraceEmitterFn,
        record_interaction_event: InteractionLogRecorderFn | None = None,
    ) -> None:
        self._native_team = NativeTeamExecutor(
            execution=execution,
            model_hint=model_hint,
            emit_trace=emit_trace,
            record_interaction_event=record_interaction_event,
            durable_recorder=execution.control,
        )

    async def invoke_team(
        self,
        request: CollaborationExecutionRequest,
    ) -> CollaborationInvocationResult:
        return await self._native_team.invoke(request)
