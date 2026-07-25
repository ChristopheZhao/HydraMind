"""Tool-call draining for orchestrated agent executions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from hydramind.control.control_plane import ControlPlane
from hydramind.control.effect_requests import EffectRequestError
from hydramind.control.episode_contracts import (
    ModelInvocationEvidence,
    ToolCallEvidence,
)
from hydramind.control.models import EffectRequest, EffectRequestScope
from hydramind.control.states import EffectRequestStatus
from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    ToolCall,
    ToolResultBlock,
    ToolSpec,
)
from hydramind.observability import (
    ObservationEventKind,
    redact_value,
    redacted_tool_result_preview,
)
from hydramind.observability.event_details import EVENT_DETAIL_SCHEMA_VERSION
from hydramind.tools.base import ToolContext, ToolExecutionMetadata


@runtime_checkable
class ToolRunner(Protocol):
    """The real, typed contract for executing tool calls returned by the harness.

    The execution loop relies on all three methods (F8); there is no
    ``getattr``/``TypeError`` fallback. The sole production implementation is
    ``hydramind.tools.ToolRegistry``.
    """

    async def run_tool_calls(
        self,
        tool_calls: tuple[ToolCall, ...],
        *,
        context: ToolContext | None = None,
    ) -> tuple[ToolResultBlock, ...]: ...

    def context_for_node(self, node_key: str, role: str) -> ToolContext: ...

    def tool_execution_metadata(
        self,
        call: ToolCall,
        *,
        context: ToolContext,
    ) -> ToolExecutionMetadata: ...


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
    ) -> None: ...


class ModelInvokerFn(Protocol):
    async def __call__(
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
    ) -> InvocationResult: ...


@dataclass(frozen=True)
class EffectRequestRedeliveryRef:
    """Bind one explicit request to one round-local tool-call occurrence."""

    round_no: int
    call_index: int
    tool_call_id: str
    request_id: str

    def __post_init__(self) -> None:
        if self.round_no < 1:
            raise ValueError("redelivery round_no must be at least 1")
        if self.call_index < 0:
            raise ValueError("redelivery call_index must not be negative")
        if not self.tool_call_id:
            raise ValueError("redelivery tool_call_id must not be empty")
        if not self.request_id:
            raise ValueError("redelivery request_id must not be empty")


@dataclass(frozen=True)
class ToolDrainResult:
    """Typed execution evidence returned to the episode Harness."""

    invocation: InvocationResult
    model_invocations: tuple[ModelInvocationEvidence, ...]
    tool_evidence: tuple[ToolCallEvidence, ...]


@dataclass(frozen=True)
class AgentToolLoop:
    """Owns tool-call drain rounds, ledger writes, and tool trace evidence."""

    control: ControlPlane
    tool_runner: ToolRunner | None
    emit_trace: TraceEmitterFn
    invoke_model: ModelInvokerFn
    max_tool_rounds: int

    async def drain_tool_calls(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        invocation: InvocationResult,
        messages: list[Message],
        system: str,
        tools: list[ToolSpec],
        agent_role: str,
        tool_origin: dict[str, Any] | None = None,
        effect_request_redeliveries: tuple[EffectRequestRedeliveryRef, ...] = (),
    ) -> ToolDrainResult:
        model_invocations = [_model_evidence(invocation, round_no=0, trace_id=trace_id)]
        tool_evidence: list[ToolCallEvidence] = []
        if self.tool_runner is None:
            return ToolDrainResult(
                invocation=invocation,
                model_invocations=tuple(model_invocations),
                tool_evidence=(),
            )
        current = invocation
        for round_no in range(1, self.max_tool_rounds + 1):
            if not current.tool_calls:
                return ToolDrainResult(
                    invocation=current,
                    model_invocations=tuple(model_invocations),
                    tool_evidence=tuple(tool_evidence),
                )
            round_origin = tool_origin if round_no == 1 else None
            tool_context = self.tool_context_for(node_key, agent_role)
            tool_results = await self.execute_tool_round(
                session_id=session_id,
                node_key=node_key,
                execution_id=execution_id,
                trace_id=trace_id,
                tool_calls=current.tool_calls,
                round_no=round_no,
                tools=tools,
                agent_role=agent_role,
                tool_context=tool_context,
                origin=round_origin,
                effect_request_redeliveries=effect_request_redeliveries,
            )
            tool_evidence.extend(
                ToolCallEvidence(
                    tool_call_id=call.id,
                    tool_name=call.name,
                    round_no=round_no,
                    is_error=tool_results[index].is_error,
                    effect_request_id=tool_results[index].effect_request_id,
                )
                for index, call in enumerate(current.tool_calls)
            )
            messages.append(
                Message(
                    role=MessageRole.ASSISTANT,
                    content=current.content,
                    tool_calls=current.tool_calls,
                    reasoning_content=_reasoning_content(current),
                )
            )
            messages.append(
                Message(role=MessageRole.TOOL, tool_results=tuple(tool_results))
            )
            current = await self.invoke_model(
                session_id=session_id,
                node_key=node_key,
                execution_id=execution_id,
                trace_id=trace_id,
                messages=messages,
                system=system,
                tools=tools,
                role=agent_role,
                round_no=round_no,
            )
            model_invocations.append(
                _model_evidence(current, round_no=round_no, trace_id=trace_id)
            )
        return ToolDrainResult(
            invocation=current,
            model_invocations=tuple(model_invocations),
            tool_evidence=tuple(tool_evidence),
        )

    async def execute_tool_round(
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
        effect_request_redeliveries: tuple[EffectRequestRedeliveryRef, ...] = (),
    ) -> list[ToolResultBlock]:
        await self.emit_trace(
            ObservationEventKind.TOOL_DRAIN_ROUND,
            session_id=session_id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            detail={
                "round": round_no,
                "tool_call_count": len(tool_calls),
                "tool_names": [call.name for call in tool_calls],
                **_origin_detail(origin),
            },
        )
        allowed_names = {tool.name for tool in tools}
        unauthorized = [
            call.name
            for call in tool_calls
            if call.name not in allowed_names
        ]
        if unauthorized:
            raise RuntimeError(
                "unauthorized tool calls: "
                f"{', '.join(sorted(set(unauthorized)))}"
            )
        tool_results: list[ToolResultBlock] = []
        for call_index, call in enumerate(tool_calls):
            typed_metadata = self.tool_execution_metadata(
                call,
                context=tool_context,
            )
            explicit_request_id = _explicit_request_id(
                effect_request_redeliveries,
                round_no=round_no,
                call_index=call_index,
                call=call,
            )
            request = await self.control.prepare_effect_request(
                session_id,
                execution_id,
                request_id=explicit_request_id,
                tool_call_id=call.id,
                tool_name=call.name,
                round_no=round_no,
                arguments=call.arguments,
                effect_scope=_effect_scope(typed_metadata),
                trace_id=trace_id,
            )
            redelivery = explicit_request_id is not None
            execution_metadata = _execution_metadata_detail(
                typed_metadata,
                request=request,
                origin=origin,
                redelivery=redelivery,
            )
            if request.status is EffectRequestStatus.PREPARED:
                await self.control.mark_effect_request_dispatched(
                    session_id,
                    request.request_id,
                    execution_id=execution_id,
                    tool_call_id=call.id,
                    intent_digest=request.intent_digest,
                    metadata=execution_metadata,
                )
            await self.emit_trace(
                ObservationEventKind.TOOL_CALL_STARTED,
                session_id=session_id,
                node_key=node_key,
                execution_id=execution_id,
                trace_id=trace_id,
                detail={
                    "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
                    "round": round_no,
                    "tool_call_id": call.id,
                    "tool_name": call.name,
                    "arguments": redact_value(call.arguments),
                    "execution_metadata": execution_metadata,
                    **_origin_detail(origin),
                },
            )
            if request.status is not EffectRequestStatus.PREPARED:
                result = _redelivery_result(call, request)
            else:
                result_batch = await self.run_tool_calls(
                    (call,),
                    node_key=node_key,
                    agent_role=agent_role,
                    context=tool_context,
                )
                result = result_batch[0]
                result_preview = redacted_tool_result_preview(result.content)
                await self.control.complete_effect_request(
                    session_id,
                    request.request_id,
                    execution_id=execution_id,
                    tool_call_id=result.tool_call_id,
                    intent_digest=request.intent_digest,
                    is_error=result.is_error,
                    result_content=result.content,
                    result_preview=result_preview,
                    content_length=len(result.content),
                    error=(
                        str(result_preview.get("content_preview"))
                        if result.is_error
                        else None
                    ),
                )
            result = result.model_copy(
                update={"effect_request_id": request.request_id}
            )
            tool_results.append(result)
            result_preview = redacted_tool_result_preview(result.content)
            await self.emit_trace(
                ObservationEventKind.TOOL_CALL_COMPLETED,
                session_id=session_id,
                node_key=node_key,
                execution_id=execution_id,
                trace_id=trace_id,
                level="error" if result.is_error else "info",
                detail={
                    "round": round_no,
                    "tool_call_id": result.tool_call_id,
                    "is_error": result.is_error,
                    **result_preview,
                    "content_length": len(result.content),
                    "execution_metadata": execution_metadata,
                    **_origin_detail(origin),
                },
            )
        return tool_results

    async def run_tool_calls(
        self,
        tool_calls: tuple[ToolCall, ...],
        *,
        node_key: str,
        agent_role: str,
        context: ToolContext | None = None,
    ) -> tuple[ToolResultBlock, ...]:
        if self.tool_runner is None:
            return ()
        context = context or self.tool_context_for(node_key, agent_role)
        return await self.tool_runner.run_tool_calls(tool_calls, context=context)

    def tool_context_for(self, node_key: str, agent_role: str) -> ToolContext:
        if self.tool_runner is None:
            return ToolContext(node_key=node_key, role=agent_role)
        return self.tool_runner.context_for_node(node_key, agent_role)

    def tool_execution_metadata(
        self,
        call: ToolCall,
        *,
        context: ToolContext,
    ) -> ToolExecutionMetadata:
        if self.tool_runner is None:
            raise RuntimeError("tool_execution_metadata requires a tool runner")
        return self.tool_runner.tool_execution_metadata(call, context=context)


def tool_call_names(tool_calls: tuple[ToolCall, ...]) -> str:
    return ", ".join(call.name for call in tool_calls) or "<unknown>"


def _model_evidence(
    invocation: InvocationResult,
    *,
    round_no: int,
    trace_id: str,
) -> ModelInvocationEvidence:
    return ModelInvocationEvidence(
        model_id=invocation.model_id,
        round_no=round_no,
        input_tokens=invocation.usage.input_tokens,
        output_tokens=invocation.usage.output_tokens,
        stop_reason=invocation.stop_reason.value,
        trace_id=trace_id,
    )


def subagent_tool_origin(
    invocation: InvocationResult,
    role: str,
) -> dict[str, Any] | None:
    subagent_id = invocation.subagent_id
    if not isinstance(subagent_id, str) or not subagent_id:
        return None
    return {
        "execution_mode": "subagent",
        "subagent_id": subagent_id,
        "subagent_role": role,
    }


def _reasoning_content(invocation: InvocationResult) -> str | None:
    value = invocation.reasoning_content
    return value if isinstance(value, str) and value else None


def _origin_detail(origin: dict[str, Any] | None) -> dict[str, Any]:
    if not origin:
        return {}
    return {"origin": dict(origin)}


def _execution_metadata_detail(
    metadata: ToolExecutionMetadata,
    *,
    request: EffectRequest,
    origin: dict[str, Any] | None,
    redelivery: bool,
) -> dict[str, Any]:
    """Render typed tool-execution metadata to the trace/ledger detail mapping.

    The typed object stays typed everywhere else; only this trace-emit point
    flattens it to a dict and attaches the Control-owned request reference.
    """

    detail = metadata.as_detail()
    detail["effect_request_id"] = request.request_id
    detail["intent_digest"] = request.intent_digest
    detail["effect_scope"] = request.effect_scope.model_dump(mode="json")
    if origin:
        detail.update(origin)
    if not redelivery:
        return detail
    detail["redelivery"] = True
    detail["redelivery_status"] = request.status.value
    if request.status is EffectRequestStatus.SUCCEEDED:
        detail["reused_result"] = True
        detail["source_tool_call_id"] = request.tool_call_id
    return detail


def _effect_scope(metadata: ToolExecutionMetadata) -> EffectRequestScope:
    return EffectRequestScope(
        risk_class=metadata.risk_class,
        side_effect_class=metadata.side_effect_class,
        idempotency_scope=metadata.idempotency_scope or "unknown",
    )


def _explicit_request_id(
    redeliveries: tuple[EffectRequestRedeliveryRef, ...],
    *,
    round_no: int,
    call_index: int,
    call: ToolCall,
) -> str | None:
    matches = tuple(
        item
        for item in redeliveries
        if item.round_no == round_no and item.call_index == call_index
    )
    if not matches:
        return None
    if len(matches) != 1:
        raise EffectRequestError(
            "ambiguous effect redelivery refs for "
            f"round {round_no}, call index {call_index}"
        )
    redelivery = matches[0]
    if redelivery.tool_call_id != call.id:
        raise EffectRequestError(
            "effect redelivery ref expected tool call "
            f"{redelivery.tool_call_id!r}, got {call.id!r}"
        )
    return redelivery.request_id


def _redelivery_result(call: ToolCall, request: EffectRequest) -> ToolResultBlock:
    if request.status is EffectRequestStatus.SUCCEEDED:
        if request.result_content is None:
            raise EffectRequestError(
                f"effect request {request.request_id!r} has no durable success result"
            )
        return ToolResultBlock(
            tool_call_id=call.id,
            content=request.result_content,
            is_error=False,
        )
    if request.status is EffectRequestStatus.FAILED:
        content = request.result_content or _closed_redelivery_content(request)
        return ToolResultBlock(tool_call_id=call.id, content=content, is_error=True)
    if request.status in (
        EffectRequestStatus.DISPATCHED,
        EffectRequestStatus.UNKNOWN,
    ):
        return ToolResultBlock(
            tool_call_id=call.id,
            content=_closed_redelivery_content(request),
            is_error=True,
        )
    raise EffectRequestError(
        f"effect request {request.request_id!r} has unsupported redelivery state "
        f"{request.status.value}"
    )


def _closed_redelivery_content(request: EffectRequest) -> str:
    return json.dumps(
        {
            "tool": request.tool_name,
            "success": False,
            "error": request.error or f"effect request is {request.status.value}",
            "effect_request_id": request.request_id,
            "effect_request_status": request.status.value,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
