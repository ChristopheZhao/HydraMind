"""Execution support helpers for ``OrchestratorAgent``."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from hydramind.control.control_plane import ControlPlane
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeOutcome,
    ExecutionEpisodeResult,
    episode_result_content,
)
from hydramind.control.interaction_state import (
    DurableInteractionKind,
)
from hydramind.control.session_durable_interactions import child_result_content
from hydramind.control.session_execution import (
    ExecutionLeaseError,
    agent_execution_observation_facts,
    assert_node_agent_execution_claim,
    validate_execution_request,
)
from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    ModelHint,
    StopReason,
    Usage,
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
from hydramind.orchestration.agent_tools import AgentToolExecutor, ToolRunner
from hydramind.orchestration.coordination_projection import DecisionProjection
from hydramind.orchestration.execution_harness import (
    ChildExecutionRefusedError,
    ExecutionEpisodeRequest,
    ExecutionHarness,
    SubagentContext,
    SubagentSpawnRequest,
)
from hydramind.orchestration.node_episode import (
    NodeEpisodeBinding,
    ReportBuilder,
    build_node_report,
    node_execution_outcome,
)
from hydramind.orchestration.subagent_spawn import SubagentSpawner

_T = TypeVar("_T")
ChildInvocation = Callable[
    [],
    Coroutine[Any, Any, ExecutionEpisodeOutcome],
]


@dataclass(frozen=True)
class AgentExecutionRuntime:
    """Owns harness invocation telemetry and execution lease heartbeats."""

    provider: ModelProvider
    subagent_spawner: SubagentSpawner
    control: ControlPlane
    emitter: Emitter | None
    model_hint: ModelHint
    tool_runner: ToolRunner | None = None
    report_builder: ReportBuilder | None = None
    child_lease_ttl_seconds: int = 120
    child_lease_heartbeat_interval_seconds: float | None = None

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
            return await invoke_node()

        invocation_task = asyncio.create_task(run_invocation())
        try:
            done, _ = await asyncio.wait(
                {invocation_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED,
            )
            if heartbeat_task in done:
                await heartbeat_task
                # A valid final put may release the claim before its observers return.
                return await invocation_task
            return await invocation_task
        finally:
            stop.set()
            if not invocation_task.done():
                invocation_task.cancel()
                try:
                    await invocation_task
                except asyncio.CancelledError:
                    pass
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
                try:
                    await self.control.heartbeat_node_execution_lease(
                        session_id, execution_id, lease_token=lease_token,
                        ttl_seconds=ttl_seconds,
                    )
                except ExecutionLeaseError:
                    session = await self.control.service.get_session(session_id)
                    attempt = next((item for node in session.nodes.values()
                                    for item in node.attempts if item.id == execution_id), None)
                    if (attempt is None or attempt.lease_token is not None
                            or attempt.admitted_outcome is None
                            or attempt.admitted_outcome.lease_token != lease_token):
                        raise
                    await self.control.get_node_execution_result(
                        session_id, execution_id, require_authorized=False,
                    )
                    return


    async def invoke_subagent(
        self, *, request: ExecutionEpisodeRequest, harness: ExecutionHarness, lease_token: str,
    ) -> ExecutionEpisodeResult:
        trace = request.trace
        if trace.execution_id is None or trace.node_key is None:
            raise RuntimeError("actual Agent execution must be admitted before spawn")
        spawn_request = SubagentSpawnRequest(
            role=request.agent.role, instructions=request.agent.instructions,
            tools=request.tools, parent_context=SubagentContext(
                seed_messages=request.messages,
                metadata={"session_id": trace.session_id, "node_key": trace.node_key},
            ),
        )
        session = await self.control.service.get_session(trace.session_id)
        attempt = next(item for item in session.nodes[trace.node_key].attempts
                       if item.id == trace.execution_id)
        validate_execution_request(
            session, attempt, request.model_dump(mode="json", exclude={"trace", "execute_tools"}),
        )
        if (attempt.harness_id != harness.name or attempt.trace_id != trace.trace_id
                or trace.session_id != session.id or trace.node_key != attempt.node_key
                or trace.execution_id != attempt.id or trace.assignment_id != attempt.assignment_id):
            raise RuntimeError("selected Harness or trace conflicts with actual execution")
        assert_node_agent_execution_claim(session, attempt, lease_token=lease_token)
        detail = AgentTurnDetail(role=request.agent.role,
                                 assignment_id=attempt.assignment_id)
        await self.emit_trace(
            ObservationEventKind.AGENT_TURN_STARTED,
            session_id=trace.session_id, node_key=trace.node_key,
            execution_id=trace.execution_id, trace_id=trace.trace_id,
            actor=request.agent.id, detail=detail.model_dump(mode="json", exclude_none=True),
        )
        await self.subagent_spawner.spawn(spawn_request, child_id=trace.execution_id,
                                         harness_name=harness.name)
        result = await harness.run_episode(request)
        return result.model_copy(update={
            "invocation": result.invocation.model_copy(update={"subagent_id": trace.execution_id}),
        })

    async def emit_committed_agent_result(self, session_id: str, execution_id: str) -> None:
        session = await self.control.service.get_session(session_id)
        attempt = next(item for node in session.nodes.values() for item in node.attempts
                       if item.id == execution_id)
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
            role=spec.role, assignment_id=attempt.assignment_id,
            delivery_authorized=delivery_authorized,
        ).model_dump(mode="json", exclude_none=True)
        await self.emit_trace(
            ObservationEventKind.AGENT_TURN_COMPLETED, session_id=session_id,
            node_key=attempt.node_key, execution_id=execution_id, trace_id=outcome.trace_id,
            actor=actor, detail={**detail, "tool_call_count": len(outcome.tool_evidence)},
        )
        message = AgentMessageSentDetail(
            **detail, content_preview=compact_text(episode_result_content(outcome)),
        )
        await self.emit_trace(
            ObservationEventKind.AGENT_MESSAGE_SENT, session_id=session_id,
            node_key=attempt.node_key, execution_id=execution_id, trace_id=outcome.trace_id,
            actor=actor, detail=message.model_dump(mode="json", exclude_none=True),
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
        turn_detail = {
            **AgentTurnDetail(
                interaction_id=interaction_id, turn_index=turn_index,
                role=spawn_request.role,
            ).model_dump(mode="json", exclude_none=True),
            "parent_execution_id": parent_execution_id,
            "assignment_id": admitted.assignment_id,
        }
        if interaction_kind == "subagent":
            await self.emit_trace(
                ObservationEventKind.AGENT_TURN_STARTED,
                session_id=session_id, node_key=node_key,
                execution_id=turn.attempt_id, trace_id=turn.trace_id or child_trace_id,
                actor=turn.agent_id, detail=turn_detail,
            )
        spawned = await self.subagent_spawner.spawn(
            spawn_request,
            child_id=turn.attempt_id,
            harness_name=child_harness.name,
        )
        binding = NodeEpisodeBinding(
            session_id=session_id, node_key=node_key, agent_role=spawned.request.role,
            execution_id=spawned.id, trace_id=child_trace_id,
            lease_token=turn.turn_lease_token, node_config=node_config,
        )
        tool_executor = AgentToolExecutor(
            control=self.control, tool_runner=self.tool_runner, emit_trace=self.emit_trace,
        )

        async def execute() -> ExecutionEpisodeOutcome:
            result = await child_harness.run_episode(ExecutionEpisodeRequest(
                agent=AgentSpec(id=actor_id, role=spawned.request.role,
                                instructions=spawned.request.instructions,
                                tools=tuple(tool.name for tool in spawned.request.tools)),
                messages=(spawned.request.parent_context.seed_messages
                          if spawned.request.parent_context is not None else ()),
                model_role=spawned.request.role, model_hint=self.model_hint,
                tools=spawned.request.tools,
                trace=AgentExecutionTrace(
                    session_id=session_id, node_key=node_key,
                    execution_id=spawned.id, trace_id=child_trace_id,
                ),
                execute_tools=tool_executor.bind(
                    session_id=session_id, node_key=node_key, execution_id=spawned.id,
                    trace_id=child_trace_id, tools=spawned.request.tools,
                    agent_role=spawned.request.role,
                ),
            ))
            report = await build_node_report(binding, result, self.report_builder)
            return node_execution_outcome(binding, report, result)

        outcome = await self._invoke_child_with_turn_lease_heartbeat(
            execute, session_id=session_id, interaction_id=interaction_id,
            turn_index=turn_index, lease_token=turn.turn_lease_token,
            lease_ttl_seconds=self.child_lease_ttl_seconds,
            lease_heartbeat_interval_seconds=self.child_lease_heartbeat_interval_seconds,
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
        if interaction_kind == "subagent":
            await self.emit_trace(
                ObservationEventKind.AGENT_TURN_COMPLETED,
                session_id=session_id, node_key=node_key,
                execution_id=turn.attempt_id, trace_id=turn.trace_id or child_trace_id,
                actor=turn.agent_id,
                detail={**turn_detail, "tool_call_count": len(outcome.tool_evidence)},
            )
            message = AgentMessageSentDetail(
                **turn_detail,
                content_preview=compact_text(child_result_content(outcome)),
            )
            await self.emit_trace(
                ObservationEventKind.AGENT_MESSAGE_SENT,
                session_id=session_id, node_key=node_key,
                execution_id=turn.attempt_id, trace_id=turn.trace_id or child_trace_id,
                actor=turn.agent_id, detail=message.model_dump(mode="json", exclude_none=True),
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
    # Carry the complete report when pending-call facts coexist with text. It
    # remains report content: never reinterpret arbitrary business output as
    # executable ToolCalls, and never drain a child's pending calls in its parent.
    if "unexecuted_tool_calls" in outcome.report.output:
        content = json.dumps(outcome.report.output, ensure_ascii=False, sort_keys=True)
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
