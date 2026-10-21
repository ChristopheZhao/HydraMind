"""Execution support helpers for ``OrchestratorAgent``."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from hydramind.control.control_plane import ControlPlane
from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.interaction_state import (
    DurableInteractionKind,
    durable_interaction_id,
)
from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    ModelHint,
    StopReason,
    ToolSpec,
    Usage,
)
from hydramind.harness.provider import ModelProvider
from hydramind.observability import (
    Emitter,
    ObservationEvent,
    ObservationEventKind,
    compact_text,
)
from hydramind.orchestration.coordination_projection import DecisionProjection
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    ExecutionHarness,
    SubagentContext,
    SubagentSpawnRequest,
)
from hydramind.orchestration.subagent_spawn import SubagentSpawner

NodeInvocation = Callable[[], Awaitable[ExecutionEpisodeOutcome]]
ChildInvocation = Callable[
    [],
    Coroutine[Any, Any, ExecutionEpisodeOutcome],
]


class ChildExecutionRefusedError(RuntimeError):
    """Control committed the child turn without authorizing it (a recorded refusal)."""


@dataclass(frozen=True)
class AgentExecutionRuntime:
    """Owns harness invocation telemetry and execution lease heartbeats."""

    provider: ModelProvider
    subagent_spawner: SubagentSpawner
    control: ControlPlane
    emitter: Emitter | None
    model_hint: ModelHint
    child_lease_ttl_seconds: int = 120
    child_lease_heartbeat_interval_seconds: float | None = None

    async def invoke_with_lease_heartbeat(
        self,
        invoke_node: NodeInvocation,
        *,
        session_id: str,
        execution_id: str,
        lease_token: str | None,
        lease_ttl_seconds: int,
        lease_heartbeat_interval_seconds: float | None,
    ) -> ExecutionEpisodeOutcome:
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
        try:
            return await invoke_node()
        finally:
            stop.set()
            await heartbeat_task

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
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
                return
            except TimeoutError:
                await self.control.heartbeat_node_execution_lease(
                    session_id,
                    execution_id,
                    lease_token=lease_token,
                    ttl_seconds=ttl_seconds,
                )

    async def invoke_subagent(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        messages: list[Message],
        system: str,
        tools: list[ToolSpec] | None,
        role: str,
        harness_id: str,
        node_config: dict[str, Any],
        child_harness: ExecutionHarness,
    ) -> InvocationResult:
        del harness_id
        seed_messages = tuple(_with_speaker_name(message, role) for message in messages)
        spawn_request = SubagentSpawnRequest(
            role=role,
            instructions=system,
            tools=tuple(tools or ()),
            parent_context=SubagentContext(
                seed_messages=seed_messages,
                metadata={"session_id": session_id, "node_key": node_key},
            ),
        )
        child_trace_id = f"{trace_id}:child:0:{role}"
        outcome = await self.invoke_child_episode(
            session_id=session_id,
            node_key=node_key,
            parent_execution_id=execution_id,
            node_config=node_config,
            interaction_id=durable_interaction_id(session_id, node_key),
            interaction_kind="subagent",
            turn_index=0,
            actor_id=role,
            spawn_request=spawn_request,
            child_trace_id=child_trace_id,
            child_harness=child_harness,
        )
        return invocation_from_child_outcome(
            outcome,
            provider_id=self.provider.name,
            subagent_id=outcome.execution_id,
        )

    async def invoke_child_episode(
        self,
        *,
        session_id: str,
        node_key: str,
        parent_execution_id: str,
        node_config: dict[str, Any],
        interaction_id: str,
        interaction_kind: DurableInteractionKind,
        turn_index: int,
        actor_id: str,
        spawn_request: SubagentSpawnRequest,
        child_trace_id: str,
        child_harness: ExecutionHarness,
        team_id: str | None = None,
        protocol_mode: str | None = None,
        topology: str | None = None,
        member_ids: tuple[str, ...] = (),
        workspace_id: str | None = None,
        decision_projection: DecisionProjection | None = None,
    ) -> ExecutionEpisodeOutcome:
        """Coordinate Control admission, spawn timing, Harness, Gate, and commit.

        ``decision_projection`` (PLAN-20260809-001 WP2a) is supplied only for
        a coordinator turn; its typed result rides into Control's commit
        unchanged, so the decision lands in the same write as the turn.
        """

        admitted = await self.control.admit_child_execution(
            session_id,
            interaction_id=interaction_id,
            node_key=node_key,
            execution_id=parent_execution_id,
            interaction_kind=interaction_kind,
            turn_index=turn_index,
            actor_id=actor_id,
            request_payload=spawn_request.model_dump(mode="json"),
            harness_id=child_harness.name,
            trace_id=child_trace_id,
            lease_owner=parent_execution_id,
            lease_ttl_seconds=self.child_lease_ttl_seconds,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
        )
        turn = admitted.turn_by_index(turn_index)
        if turn is not None and turn.status.value == "completed":
            if turn.admitted_outcome is None:
                raise RuntimeError(
                    f"Control returned incomplete committed child authority for "
                    f"{interaction_id}:{turn_index}"
                )
            return turn.admitted_outcome
        if (
            turn is None
            or turn.attempt_id is None
            or turn.turn_lease_token is None
        ):
            raise RuntimeError(
                f"Control admission omitted child occurrence for "
                f"{interaction_id}:{turn_index}"
            )
        spawned = await self.subagent_spawner.spawn(
            spawn_request,
            child_id=turn.attempt_id,
            harness_name=child_harness.name,
        )
        child_session = await self.control.service.get_session(session_id)
        outcome = await self._invoke_child_with_turn_lease_heartbeat(
            lambda: child_harness.run_episode(
                ExecutionEpisodeRequest(
                    session=child_session,
                    node_key=node_key,
                    agent_role=spawned.request.role,
                    node_config=node_config,
                    execution_id=spawned.id,
                    trace_id=child_trace_id,
                    lease_token=turn.turn_lease_token,
                    delegation=spawned.request,
                )
            ),
            session_id=session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            lease_token=turn.turn_lease_token,
            lease_ttl_seconds=self.child_lease_ttl_seconds,
            lease_heartbeat_interval_seconds=(
                self.child_lease_heartbeat_interval_seconds
            ),
        )
        committed = await self.control.consume_child_execution_outcome(
            session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            outcome=outcome,
            decision=(
                None if decision_projection is None else decision_projection(outcome)
            ),
        )
        if committed.status.value != "completed":
            gate = committed.committed_gate_result
            facts = (
                ", ".join(
                    f"{item.evaluator_ref}={item.status.value}"
                    for item in gate.evaluator_results
                )
                if gate is not None
                else "missing"
            )
            raise ChildExecutionRefusedError(
                f"child execution {spawned.id!r} was not authorized: {facts}"
            )
        return outcome

    async def _invoke_child_with_turn_lease_heartbeat(
        self,
        invoke_child: ChildInvocation,
        *,
        session_id: str,
        interaction_id: str,
        turn_index: int,
        lease_token: str,
        lease_ttl_seconds: int,
        lease_heartbeat_interval_seconds: float | None,
    ) -> ExecutionEpisodeOutcome:
        stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_turn_lease_until_stopped(
                session_id=session_id,
                interaction_id=interaction_id,
                turn_index=turn_index,
                lease_token=lease_token,
                ttl_seconds=lease_ttl_seconds,
                interval_seconds=resolve_lease_heartbeat_interval_seconds(
                    lease_ttl_seconds,
                    lease_heartbeat_interval_seconds,
                ),
                stop=stop,
            )
        )
        child_task: asyncio.Task[ExecutionEpisodeOutcome] = asyncio.create_task(
            invoke_child()
        )
        try:
            done, _ = await asyncio.wait(
                {child_task, heartbeat_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if heartbeat_task in done:
                heartbeat_error = heartbeat_task.exception()
                if heartbeat_error is None:
                    heartbeat_error = RuntimeError(
                        "child turn lease heartbeat stopped before the child episode"
                    )
                child_task.cancel()
                await asyncio.gather(child_task, return_exceptions=True)
                raise heartbeat_error
            return await child_task
        finally:
            stop.set()
            if not child_task.done():
                child_task.cancel()
                await asyncio.gather(child_task, return_exceptions=True)
            await heartbeat_task

    async def _heartbeat_turn_lease_until_stopped(
        self,
        *,
        session_id: str,
        interaction_id: str,
        turn_index: int,
        lease_token: str,
        ttl_seconds: int,
        interval_seconds: float,
        stop: asyncio.Event,
    ) -> None:
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
                return
            except TimeoutError:
                await self.control.heartbeat_turn_lease(
                    session_id,
                    interaction_id=interaction_id,
                    turn_index=turn_index,
                    lease_token=lease_token,
                    ttl_seconds=ttl_seconds,
                )

    async def invoke_model(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        messages: list[Message],
        system: str,
        tools: list[ToolSpec] | None,
        role: str,
        round_no: int,
    ) -> InvocationResult:
        await self.emit_trace(
            ObservationEventKind.MODEL_INVOKE_STARTED,
            session_id=session_id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            detail={
                "role": role,
                "round": round_no,
                "message_count": len(messages),
                "tool_count": len(tools or ()),
                "model_hint": self.model_hint.value,
            },
        )
        result = await self.provider.complete(
            messages=messages,
            system=system,
            tools=tools,
            role=role,
            model_hint=self.model_hint,
        )
        await self.emit_trace(
            ObservationEventKind.MODEL_INVOKE_COMPLETED,
            session_id=session_id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            detail={
                "role": role,
                "round": round_no,
                "model_id": result.model_id,
                "stop_reason": result.stop_reason.value,
                "tool_call_count": len(result.tool_calls),
                "content_preview": compact_text(result.content),
                "usage": result.usage.model_dump(),
            },
        )
        return result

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
    """Stamp the acting agent's role as ``Message.name`` (speaker identity).

    Only fills an absent name and only for user/assistant turns (system/tool
    messages have no speaker identity). Preserves any name the producer already
    set, so peer-authored messages keep their own speaker identity (S94).
    """

    if not role or message.name is not None:
        return message
    if message.role not in (MessageRole.USER, MessageRole.ASSISTANT):
        return message
    return message.model_copy(update={"name": role})


def new_trace_id(session_id: str, node_key: str) -> str:
    return f"trace-{session_id}-{node_key}-{uuid.uuid4().hex[:8]}"


def invocation_from_child_outcome(
    outcome: ExecutionEpisodeOutcome,
    *,
    provider_id: str,
    subagent_id: str,
) -> InvocationResult:
    """Project one committed child outcome back to its parent Harness."""

    content = outcome.final_result
    if content is None:
        text = outcome.report.output.get("text")
        content = (
            text
            if isinstance(text, str)
            else json.dumps(
                outcome.report.output,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        )
    last = outcome.model_invocations[-1] if outcome.model_invocations else None
    stop_reason = StopReason.END_TURN
    if last is not None and last.stop_reason is not None:
        try:
            stop_reason = StopReason(last.stop_reason)
        except ValueError:
            pass
    return InvocationResult(
        provider_id=provider_id,
        content=content,
        stop_reason=stop_reason,
        usage=Usage(
            input_tokens=sum(item.input_tokens for item in outcome.model_invocations),
            output_tokens=sum(item.output_tokens for item in outcome.model_invocations),
        ),
        model_id=last.model_id if last is not None else None,
        subagent_id=subagent_id,
        subagent_summary=content,
    )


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
