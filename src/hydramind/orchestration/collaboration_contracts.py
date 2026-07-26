"""Shared contracts for orchestration collaboration executors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    ModelInvocationEvidence,
    ToolCallEvidence,
)
from hydramind.control.interaction_state import (
    DurableInteraction,
    DurableInteractionKind,
    DurableTurn,
)
from hydramind.control.models import InteractionLogRecord
from hydramind.harness.base import (
    InvocationResult,
    Message,
    ToolCall,
    ToolResultBlock,
    ToolSpec,
)
from hydramind.mas.protocol_outcomes import CoordinatorOutcome, VoteOutcome
from hydramind.observability import ObservationEventKind
from hydramind.tools.base import ToolContext

if TYPE_CHECKING:
    from hydramind.orchestration.execution_harness import ExecutionHarness


class TraceEmitterFn(Protocol):
    async def __call__(
        self,
        kind: ObservationEventKind,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        detail: dict[str, Any] | None = None,
        level: str = "info",
        actor: str | None = None,
    ) -> None: ...


class InteractionLogRecorderFn(Protocol):
    async def __call__(
        self,
        record: InteractionLogRecord,
    ) -> InteractionLogRecord: ...


class DurableInteractionRecorder(Protocol):
    """Control-owned seam for writing AUTHORITATIVE durable interaction state.

    Distinct from ``InteractionLogRecorderFn`` (preview projection). The team
    executor admits child claims and records authoritative results through this
    seam so only Control mutates durable state.
    """

    async def start_interaction(
        self,
        session_id: str,
        *,
        interaction_id: str,
        node_key: str,
        execution_id: str,
        team_id: str,
        protocol_mode: str,
        topology: str,
        member_ids: tuple[str, ...] = (),
        workspace_id: str | None = None,
    ) -> DurableInteraction: ...

    async def admit_child_execution(
        self,
        session_id: str,
        *,
        interaction_id: str,
        node_key: str,
        execution_id: str,
        interaction_kind: DurableInteractionKind,
        turn_index: int,
        actor_id: str,
        request_payload: dict[str, Any],
        harness_id: str,
        trace_id: str,
        lease_owner: str,
        lease_ttl_seconds: int = 120,
        lease_token: str | None = None,
        team_id: str | None = None,
        protocol_mode: str | None = None,
        topology: str | None = None,
        member_ids: tuple[str, ...] = (),
        workspace_id: str | None = None,
    ) -> DurableInteraction: ...

    async def consume_child_execution_outcome(
        self,
        session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        outcome: ExecutionEpisodeOutcome,
    ) -> DurableTurn: ...

    async def commit_interaction_result(
        self,
        session_id: str,
        *,
        interaction_id: str,
        execution_id: str,
        vote: VoteOutcome | None = None,
        coordinator: CoordinatorOutcome | None = None,
    ) -> DurableInteraction: ...

    async def fail_interaction(
        self,
        session_id: str,
        *,
        interaction_id: str,
        error: str,
    ) -> DurableInteraction: ...

    async def find_resumable_interaction(
        self, session_id: str, node_key: str
    ) -> DurableInteraction | None: ...

    async def mark_interaction_resumed(
        self,
        session_id: str,
        *,
        interaction_id: str,
        recovered_from_turn_index: int,
    ) -> DurableInteraction: ...


class ToolRoundExecutorFn(Protocol):
    async def __call__(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        tool_calls: tuple[ToolCall, ...],
        round_no: int,
        tools: list[ToolSpec],
        agent_role: str,
        tool_context: ToolContext,
        origin: dict[str, Any] | None,
    ) -> list[ToolResultBlock]: ...


class ToolContextFactoryFn(Protocol):
    def __call__(self, node_key: str, agent_role: str) -> ToolContext: ...


@dataclass(frozen=True)
class CollaborationExecutionRequest:
    """Inputs needed to execute one collaboration node."""

    session_id: str
    node_key: str
    execution_id: str
    trace_id: str
    messages: list[Message]
    system: str
    tools: list[ToolSpec] | None
    agent_role: str
    node_config: dict[str, Any]
    harness_id: str
    child_harness: ExecutionHarness | None


@dataclass(frozen=True)
class CollaborationInvocationResult:
    """Typed team result plus every invocation/effect occurrence it produced."""

    invocation: InvocationResult
    model_invocations: tuple[ModelInvocationEvidence, ...]
    tool_evidence: tuple[ToolCallEvidence, ...]


__all__ = [
    "CollaborationExecutionRequest",
    "CollaborationInvocationResult",
    "DurableInteractionRecorder",
    "InteractionLogRecorderFn",
    "ToolContextFactoryFn",
    "ToolRoundExecutorFn",
    "TraceEmitterFn",
]
