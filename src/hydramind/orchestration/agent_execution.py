"""Execution support helpers for ``OrchestratorAgent``."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from hydramind.control.control_plane import ControlPlane
from hydramind.control.episode_contracts import (
    ExecutionEpisodeResult,
    episode_result_content,
)
from hydramind.control.session_execution import (
    ExecutionLeaseError,
    agent_execution_observation_facts,
    assert_node_agent_execution_claim,
    validate_execution_request,
)
from hydramind.harness.base import (
    Message,
    MessageRole,
    ModelHint,
)
from hydramind.harness.provider import ModelProvider
from hydramind.mas import AgentSpec
from hydramind.observability import (
    Emitter,
    ObservationEvent,
    ObservationEventKind,
    compact_text,
)
from hydramind.observability.event_details import AgentMessageSentDetail, AgentTurnDetail
from hydramind.orchestration.agent_tools import ToolRunner
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    ExecutionHarness,
    SubagentContext,
    SubagentSpawnRequest,
)
from hydramind.orchestration.node_episode import ReportBuilder
from hydramind.orchestration.subagent_spawn import SubagentSpawner

_T = TypeVar("_T")


@dataclass(frozen=True)
class AgentExecutionRuntime:
    """Owns harness invocation telemetry and single-claim execution lease heartbeats."""

    provider: ModelProvider
    subagent_spawner: SubagentSpawner
    control: ControlPlane
    emitter: Emitter | None
    model_hint: ModelHint
    tool_runner: ToolRunner | None = None
    report_builder: ReportBuilder | None = None

    async def invoke_with_lease_heartbeat(
        self,
        invoke_node: Callable[[], Awaitable[_T]],
        *,
        session_id: str,
        execution_id: str,
        lease_token: str | None,
        lease_ttl_seconds: int,
        lease_heartbeat_interval_seconds: float | None,
    ) -> _T:
        if lease_token is None:
            return await invoke_node()
        stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_execution_lease_until_stopped(
                session_id=session_id,
                execution_id=execution_id,
                lease_token=lease_token,
                ttl_seconds=lease_ttl_seconds,
                interval_seconds=resolve_lease_heartbeat_interval_seconds(
                    lease_ttl_seconds,
                    lease_heartbeat_interval_seconds,
                ),
                stop=stop,
            )
        )

        async def run_invocation() -> _T:
            try:
                return await invoke_node()
            finally:
                stop.set()

        invocation_task = asyncio.create_task(run_invocation())
        done, _ = await asyncio.wait(
            {invocation_task, heartbeat_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if invocation_task in done:
            stop.set()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            return await invocation_task
        heartbeat_exc = heartbeat_task.exception()
        if heartbeat_exc is None:
            return await invocation_task
        invocation_task.cancel()
        await asyncio.gather(invocation_task, return_exceptions=True)
        raise heartbeat_exc

    async def _heartbeat_execution_lease_until_stopped(
        self,
        *,
        session_id: str,
        execution_id: str,
        lease_token: str,
        ttl_seconds: int,
        interval_seconds: float,
        stop: asyncio.Event,
    ) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
            except TimeoutError:
                try:
                    await self.control.heartbeat_node_execution_lease(
                        session_id,
                        execution_id,
                        lease_token=lease_token,
                        ttl_seconds=ttl_seconds,
                    )
                except ExecutionLeaseError:
                    session = await self.control.service.get_session(session_id)
                    attempt = next(
                        (
                            item
                            for node in session.nodes.values()
                            for item in node.attempts
                            if item.id == execution_id
                        ),
                        None,
                    )
                    if (
                        attempt is None
                        or attempt.admitted_outcome is None
                        or attempt.admitted_outcome.lease_token != lease_token
                    ):
                        raise
                    await self.control.get_node_execution_result(
                        session_id,
                        execution_id,
                        require_authorized=False,
                    )
                    return

    async def invoke_subagent(
        self,
        *,
        request: ExecutionEpisodeRequest,
        harness: ExecutionHarness,
        lease_token: str,
    ) -> ExecutionEpisodeResult:
        trace = request.trace
        if trace.execution_id is None or trace.node_key is None:
            raise RuntimeError("actual Agent execution must be admitted before spawn")
        spawn_request = SubagentSpawnRequest(
            role=request.agent.role,
            instructions=request.agent.instructions,
            tools=request.tools,
            parent_context=SubagentContext(
                seed_messages=request.messages,
                metadata={"session_id": trace.session_id, "node_key": trace.node_key},
            ),
        )
        session = await self.control.service.get_session(trace.session_id)
        attempt = next(
            item for item in session.nodes[trace.node_key].attempts if item.id == trace.execution_id
        )
        validate_execution_request(
            session,
            attempt,
            request.model_dump(mode="json", exclude={"trace", "execute_tools"}),
        )
        if (
            attempt.harness_id != harness.name
            or attempt.trace_id != trace.trace_id
            or trace.session_id != session.id
            or trace.node_key != attempt.node_key
            or trace.execution_id != attempt.id
            or trace.assignment_id != attempt.assignment_id
        ):
            raise RuntimeError("selected Harness or trace conflicts with actual execution")
        assert_node_agent_execution_claim(session, attempt, lease_token=lease_token)
        detail = AgentTurnDetail(
            role=request.agent.role,
            assignment_id=attempt.assignment_id,
        )
        await self.emit_trace(
            ObservationEventKind.AGENT_TURN_STARTED,
            session_id=trace.session_id,
            node_key=trace.node_key,
            execution_id=trace.execution_id,
            trace_id=trace.trace_id,
            actor=request.agent.id,
            detail=detail.model_dump(mode="json", exclude_none=True),
        )
        await self.subagent_spawner.spawn(
            spawn_request,
            child_id=trace.execution_id,
            harness_name=harness.name,
        )
        result = await harness.run_episode(request)
        return result.model_copy(
            update={
                "invocation": result.invocation.model_copy(
                    update={"subagent_id": trace.execution_id}
                ),
            }
        )

    async def emit_committed_agent_result(self, session_id: str, execution_id: str) -> None:
        session = await self.control.service.get_session(session_id)
        attempt = next(
            item
            for node in session.nodes.values()
            for item in node.attempts
            if item.id == execution_id
        )
        if attempt.episode_receipt is None:
            return
        facts = agent_execution_observation_facts(session, execution_id)
        if facts is None:
            return
        outcome, delivery_authorized = facts
        spec = attempt.node_spec_snapshot
        if spec is None:
            raise RuntimeError("committed actual execution lost its original node specification")
        configured = spec.config.get("mas_agent")
        actor = AgentSpec.model_validate(configured).id if configured is not None else spec.role
        detail = AgentTurnDetail(
            role=spec.role,
            assignment_id=attempt.assignment_id,
            delivery_authorized=delivery_authorized,
        ).model_dump(mode="json", exclude_none=True)
        await self.emit_trace(
            ObservationEventKind.AGENT_TURN_COMPLETED,
            session_id=session_id,
            node_key=attempt.node_key,
            execution_id=execution_id,
            trace_id=outcome.trace_id,
            actor=actor,
            detail={**detail, "tool_call_count": len(outcome.tool_evidence)},
        )
        message = AgentMessageSentDetail(
            **detail,
            content_preview=compact_text(episode_result_content(outcome)),
        )
        await self.emit_trace(
            ObservationEventKind.AGENT_MESSAGE_SENT,
            session_id=session_id,
            node_key=attempt.node_key,
            execution_id=execution_id,
            trace_id=outcome.trace_id,
            actor=actor,
            detail=message.model_dump(mode="json", exclude_none=True),
        )

    async def emit_trace(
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
    ) -> None:
        if self.emitter is None:
            return
        await self.emitter.emit(
            ObservationEvent(
                kind=kind,
                session_id=session_id,
                node_key=node_key,
                trace_id=trace_id,
                execution_id=execution_id,
                source="orchestration",
                level=level,
                actor=actor,
                detail=detail or {},
            )
        )


def _with_speaker_name(message: Message, role: str) -> Message:
    """Stamp the acting agent's role as ``Message.name`` (speaker identity)."""

    if not role or message.name is not None:
        return message
    if message.role not in (MessageRole.USER, MessageRole.ASSISTANT):
        return message
    return message.model_copy(update={"name": role})


def new_trace_id(session_id: str, node_key: str) -> str:
    return f"trace-{session_id}-{node_key}-{uuid.uuid4().hex[:8]}"


def resolve_lease_heartbeat_interval_seconds(
    ttl_seconds: int,
    requested: float | None,
) -> float:
    if ttl_seconds <= 0:
        raise ValueError("lease_ttl_seconds must be positive")
    if requested is not None:
        if requested <= 0:
            raise ValueError("lease_heartbeat_interval_seconds must be positive")
        return requested
    return max(1.0, min(float(ttl_seconds) / 3.0, 60.0))
