"""The shared single-Agent model/tool loop, independent of node governance."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeResult,
    ModelInvocationEvidence,
    ToolCallEvidence,
    ToolPermissionViolation,
)
from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    ModelHint,
    ToolCall,
    ToolResultBlock,
    ToolSpec,
)
from hydramind.harness.provider import ModelProvider
from hydramind.mas import AgentSpec
from hydramind.observability import Emitter, ObservationEvent, ObservationEventKind, compact_text
from hydramind.orchestration.builtin_prompts.compactor import COMPACTOR_SYSTEM_PROMPT


class CompactionResult(BaseModel):
    """Outcome of a context-compaction request owned by the execution harness."""

    model_config = ConfigDict(frozen=True)

    session_id: str
    summary: str
    tokens_before: int = 0
    tokens_after: int = 0
    compacted_messages: tuple[Message, ...] = ()


class SubagentContext(BaseModel):
    """Optional context bundle the parent passes into a fresh subagent."""

    model_config = ConfigDict(frozen=True)

    seed_messages: tuple[Message, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExecutionHarnessFeature(StrEnum):
    """Portable execution-harness features owned above the provider seam."""

    MULTI_TURN = "multi_turn"
    SUBAGENTS = "subagents"
    TEAM_INTERACTION = "team_interaction"
    COMPACTION = "compaction"
    TOOL_LOOP_STRATEGY = "tool_loop_strategy"
    OBSERVABILITY_EMISSION = "observability_emission"
    VERIFIER_INTEGRATION = "verifier_integration"
    RECOVERY_STRATEGY = "recovery_strategy"
    BUDGET_POLICY = "budget_policy"


_HARNESS_CAPABILITY_FIELD_BY_FEATURE: dict[ExecutionHarnessFeature, str] = {
    ExecutionHarnessFeature.MULTI_TURN: "supports_multi_turn",
    ExecutionHarnessFeature.SUBAGENTS: "supports_subagents",
    ExecutionHarnessFeature.TEAM_INTERACTION: "supports_team_interaction",
    ExecutionHarnessFeature.COMPACTION: "supports_compaction",
    ExecutionHarnessFeature.TOOL_LOOP_STRATEGY: "supports_tool_loop_strategy",
    ExecutionHarnessFeature.OBSERVABILITY_EMISSION: "supports_observability_emission",
    ExecutionHarnessFeature.VERIFIER_INTEGRATION: "supports_verifier_integration",
    ExecutionHarnessFeature.RECOVERY_STRATEGY: "supports_recovery_strategy",
    ExecutionHarnessFeature.BUDGET_POLICY: "supports_budget_policy",
}


class ExecutionHarnessCapabilityError(RuntimeError):
    """Raised when the execution harness cannot satisfy a required feature."""


class ExecutionHarnessCapabilities(BaseModel):
    """Harness-owned support declaration for broad execution policy.

    This is the capability surface orchestration consumes above the provider
    seam; callers should require features through this type.
    """

    model_config = ConfigDict(frozen=True)

    supports_multi_turn: bool = True
    supports_subagents: bool = True
    supports_team_interaction: bool = True
    supports_compaction: bool = False
    supports_tool_loop_strategy: bool = True
    supports_observability_emission: bool = True
    supports_verifier_integration: bool = True
    supports_recovery_strategy: bool = True
    supports_budget_policy: bool = True
    max_context_tokens: int = Field(default=0, ge=0)
    notes: str = ""

    def supports(self, *features: ExecutionHarnessFeature) -> bool:
        """Return whether all requested execution-harness features are present."""

        return all(
            getattr(self, _HARNESS_CAPABILITY_FIELD_BY_FEATURE[feature])
            for feature in features
        )

    def require(
        self,
        *features: ExecutionHarnessFeature,
        harness_name: str = "execution harness",
        operation: str | None = None,
    ) -> None:
        """Raise if any requested execution-harness feature is unavailable."""

        missing = [
            feature
            for feature in features
            if not getattr(self, _HARNESS_CAPABILITY_FIELD_BY_FEATURE[feature])
        ]
        if not missing:
            return
        missing_names = ", ".join(feature.value for feature in missing)
        suffix = f" required for {operation}" if operation else ""
        raise ExecutionHarnessCapabilityError(
            f"{harness_name} does not support execution harness feature: "
            f"{missing_names}{suffix}"
        )


class SubagentSpawnRequest(BaseModel):
    """Typed request for harness-owned subagent/team-member creation."""

    model_config = ConfigDict(frozen=True)

    role: str
    instructions: str
    tools: tuple[ToolSpec, ...] = ()
    parent_context: SubagentContext | None = None


class ContextCompactionRequest(BaseModel):
    """Typed request for harness-owned context compaction policy."""

    model_config = ConfigDict(frozen=True)

    session_id: str
    keep_last_n: int = Field(default=20, ge=0)
    messages: tuple[Message, ...] = ()
    system: str | None = None
    role: str = "compactor"
    max_tokens: int | None = Field(default=None, ge=1)


@runtime_checkable
class ExecutionHarnessRuntime(Protocol):
    """Operational harness surface for capability declaration + compaction policy.

    It is intentionally distinct from the model/provider seam. Direct model turns
    go through ``ModelProvider.complete``. The harness declares its sub-agent
    *capability policy* here (``capabilities``) and homes in-episode context
    compaction (``compact_context``) — but it does NOT spawn: per ADR-0012 the
    spawn ACT is orchestration-owned (``SubagentSpawner``), fed the harness's typed
    delegation request (``SubagentSpawnRequest``) + this capability policy.
    """

    capabilities: ExecutionHarnessCapabilities

    async def compact_context(
        self,
        request: ContextCompactionRequest,
    ) -> CompactionResult: ...


class ProviderExecutionHarnessRuntime:
    """Harness-owned runtime surface backed by a fixed model provider.

    Providers stay pure model-call dependencies. This runtime owns the sub-agent
    *capability declaration* and compaction policy while delegating individual
    model turns to ``ModelProvider.complete``. It does NOT spawn sub-agents: the
    spawn ACT is orchestration-owned (``hydramind.orchestration.subagent_spawn``),
    which consults this ``capabilities`` policy (ADR-0012 narrow harness).
    """

    def __init__(
        self,
        provider: ModelProvider,
        *,
        enable_compaction: bool = True,
    ) -> None:
        self._provider = provider
        self.capabilities = ExecutionHarnessCapabilities(
            supports_multi_turn=True,
            supports_subagents=True,
            supports_team_interaction=True,
            supports_compaction=enable_compaction,
            supports_tool_loop_strategy=True,
            supports_observability_emission=True,
            supports_verifier_integration=True,
            supports_recovery_strategy=True,
            supports_budget_policy=True,
            max_context_tokens=provider.context_limit(),
            notes=(
                "Provider-backed execution runtime. The sub-agent capability "
                "policy and context compaction are owned here; the spawn act is "
                "orchestration-owned; model calls use ModelProvider.complete."
            ),
        )

    async def compact_context(
        self,
        request: ContextCompactionRequest,
    ) -> CompactionResult:
        """Compact older messages via the ``compactor`` model route while keeping the tail intact."""

        self.capabilities.require(
            ExecutionHarnessFeature.COMPACTION,
            harness_name=self._provider.name,
            operation="compact_context",
        )
        tokens_before = _estimate_messages_tokens(request.messages)
        if not request.messages or len(request.messages) <= request.keep_last_n:
            return CompactionResult(
                session_id=request.session_id,
                summary="",
                tokens_before=tokens_before,
                tokens_after=tokens_before,
                compacted_messages=request.messages,
            )
        split_at = len(request.messages) - request.keep_last_n
        while (
            0 < split_at < len(request.messages)
            and (
                request.messages[split_at].role is MessageRole.TOOL
                or bool(request.messages[split_at].tool_results)
            )
        ):
            split_at -= 1
        if split_at <= 0:
            return CompactionResult(
                session_id=request.session_id,
                summary="",
                tokens_before=tokens_before,
                tokens_after=tokens_before,
                compacted_messages=request.messages,
            )
        older = request.messages[:split_at]
        kept = request.messages[split_at:]
        transcript = _format_messages_for_compaction(older)
        invocation = await self._provider.complete(
            messages=[Message(role=MessageRole.USER, content=transcript)],
            system=request.system or COMPACTOR_SYSTEM_PROMPT,
            role=request.role,
            max_tokens=request.max_tokens,
        )
        summary = invocation.content.strip()
        summary_message = Message(
            role=MessageRole.USER,
            content=f"[Compacted prior context]\n{summary}",
            name="compactor",
        )
        compacted = (summary_message, *kept)
        return CompactionResult(
            session_id=request.session_id,
            summary=summary,
            tokens_before=tokens_before,
            tokens_after=_estimate_messages_tokens(compacted),
            compacted_messages=compacted,
        )


class ToolRoundResult(BaseModel):
    """A scoped tool capability returns results or a batch permission refusal."""

    model_config = ConfigDict(frozen=True)
    tool_results: tuple[ToolResultBlock, ...] = ()
    tool_permission_violations: tuple[ToolPermissionViolation, ...] = ()


def check_tool_permissions(
    calls: tuple[ToolCall, ...], *, tools: tuple[ToolSpec, ...],
    trace_id: str, model_round_no: int,
) -> tuple[ToolPermissionViolation, ...]:
    allowed = tuple(tool.name for tool in tools)
    return tuple(
        ToolPermissionViolation(
            trace_id=trace_id, model_round_no=model_round_no, call_index=index,
            tool_call_id=call.id, tool_name=call.name, allowed_tool_names=allowed,
        )
        for index, call in enumerate(calls) if call.name not in allowed
    )


@runtime_checkable
class ToolRoundExecutor(Protocol):
    async def __call__(
        self, tool_calls: tuple[ToolCall, ...], *, round_no: int
    ) -> ToolRoundResult: ...


class ExecutionEpisodeRequest(BaseModel):
    """An Agent's permitted context and model parameters, without a node contract."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    agent: AgentSpec
    messages: tuple[Message, ...]
    model_role: str
    model_hint: ModelHint = ModelHint.BALANCED
    max_tokens: int | None = None
    tools: tuple[ToolSpec, ...] = ()
    trace: AgentExecutionTrace
    execute_tools: ToolRoundExecutor | None = None


@runtime_checkable
class ExecutionHarness(Protocol):
    name: str

    async def run_episode(self, request: ExecutionEpisodeRequest) -> ExecutionEpisodeResult: ...


@dataclass(frozen=True)
class ExecutionHarnessDependencies:
    provider: ModelProvider
    emitter: Emitter | None = None
    max_tool_rounds: int = 4


ExecutionHarnessFactory = Callable[[ExecutionHarnessDependencies], ExecutionHarness]


def default_execution_harness_factory(deps: ExecutionHarnessDependencies) -> ExecutionHarness:
    return HydraMindExecutionHarness(
        provider=deps.provider, emitter=deps.emitter, max_tool_rounds=deps.max_tool_rounds
    )


class HydraMindExecutionHarness:
    """One initial model call followed by at most N tool/result/model rounds."""

    name = "HydraMindExecutionHarness"

    def __init__(
        self, *, provider: ModelProvider, emitter: Emitter | None = None,
        max_tool_rounds: int = 4,
        compaction_runtime: ExecutionHarnessRuntime | None = None,
        compact_threshold_tokens: int | None = None,
        compact_keep_last_n: int = 6,
    ) -> None:
        self._provider = provider
        self._emitter = emitter
        self._max_tool_rounds = max_tool_rounds
        self._compaction_runtime = compaction_runtime
        self._compact_threshold_tokens = compact_threshold_tokens
        self._compact_keep_last_n = compact_keep_last_n

    async def run_episode(self, request: ExecutionEpisodeRequest) -> ExecutionEpisodeResult:
        messages = list(request.messages)
        current = await self._invoke_model(request, messages, round_no=0)
        model_evidence = [_model_evidence(current, 0, request.trace.trace_id)]
        tool_evidence: list[ToolCallEvidence] = []
        violations: tuple[ToolPermissionViolation, ...] = ()
        for model_round_no in range(self._max_tool_rounds + 1):
            violations = check_tool_permissions(
                current.tool_calls, tools=request.tools,
                trace_id=request.trace.trace_id, model_round_no=model_round_no,
            )
            if (violations or not current.tool_calls or request.execute_tools is None
                    or model_round_no == self._max_tool_rounds):
                break
            round_no = model_round_no + 1
            batch = await request.execute_tools(current.tool_calls, round_no=round_no)
            if batch.tool_permission_violations:
                violations = batch.tool_permission_violations
                break
            results = batch.tool_results
            if len(results) != len(current.tool_calls) or any(
                result.tool_call_id != call.id
                for call, result in zip(current.tool_calls, results, strict=True)
            ):
                raise RuntimeError("tool results do not match the requested call occurrences")
            tool_evidence.extend(
                ToolCallEvidence(
                    tool_call_id=call.id, tool_name=call.name, round_no=round_no,
                    is_error=result.is_error, effect_request_id=result.effect_request_id,
                )
                for call, result in zip(current.tool_calls, results, strict=True)
            )
            messages.append(Message(
                role=MessageRole.ASSISTANT, content=current.content,
                tool_calls=current.tool_calls, reasoning_content=current.reasoning_content,
            ))
            messages.append(Message(role=MessageRole.TOOL, tool_results=results))
            if (
                self._compact_threshold_tokens is not None
                and len(messages) > self._compact_keep_last_n
                and _estimate_messages_tokens(messages) > self._compact_threshold_tokens
            ):
                compaction_runtime = (
                    self._compaction_runtime
                    or ProviderExecutionHarnessRuntime(self._provider)
                )
                compacted = await compaction_runtime.compact_context(
                    ContextCompactionRequest(
                        session_id=request.trace.session_id,
                        keep_last_n=self._compact_keep_last_n,
                        messages=tuple(messages),
                    )
                )
                messages = list(compacted.compacted_messages)
            current = await self._invoke_model(request, messages, round_no=round_no)
            model_evidence.append(_model_evidence(current, round_no, request.trace.trace_id))
        return ExecutionEpisodeResult(
            invocation=current, harness_id=self.name,
            model_invocations=tuple(model_evidence), tool_evidence=tuple(tool_evidence),
            tool_permission_violations=violations,
            trace_event_refs=(f"{request.trace.trace_id}:episode:{self.name}",),
        )

    async def _invoke_model(
        self, request: ExecutionEpisodeRequest, messages: list[Message], *, round_no: int,
    ) -> InvocationResult:
        await self._emit(request, ObservationEventKind.MODEL_INVOKE_STARTED, {
            "role": request.model_role, "round": round_no,
            "message_count": len(messages), "tool_count": len(request.tools),
            "model_hint": request.model_hint.value,
        })
        result = await self._provider.complete(
            messages=messages, system=request.agent.instructions,
            tools=list(request.tools) or None, role=request.model_role,
            model_hint=request.model_hint, max_tokens=request.max_tokens,
        )
        await self._emit(request, ObservationEventKind.MODEL_INVOKE_COMPLETED, {
            "role": request.model_role, "round": round_no,
            "model_id": result.model_id, "stop_reason": result.stop_reason.value,
            "tool_call_count": len(result.tool_calls),
            "content_preview": compact_text(result.content), "usage": result.usage.model_dump(),
        })
        return result

    async def _emit(
        self, request: ExecutionEpisodeRequest, kind: ObservationEventKind,
        detail: dict[str, Any],
    ) -> None:
        if self._emitter is not None:
            await self._emitter.emit(ObservationEvent(
                kind=kind, **request.trace.model_dump(), actor=request.agent.id,
                source="orchestration", detail=detail,
            ))


def _estimate_messages_tokens(messages: tuple[Message, ...] | list[Message]) -> int:
    total_chars = 0
    for msg in messages:
        total_chars += len(msg.content)
        if msg.reasoning_content:
            total_chars += len(msg.reasoning_content)
        for call in msg.tool_calls:
            total_chars += len(call.name) + len(str(call.arguments))
        for res in msg.tool_results:
            total_chars += len(res.content)
    return max(0, (total_chars + 3) // 4)


def _format_messages_for_compaction(messages: tuple[Message, ...]) -> str:
    lines: list[str] = []
    for msg in messages:
        speaker = msg.name or msg.role.value
        if msg.tool_results:
            for res in msg.tool_results:
                status = " error" if res.is_error else ""
                lines.append(f"[tool:{res.tool_call_id}{status}] {res.content}")
            continue
        if msg.content:
            lines.append(f"[{speaker}] {msg.content}")
        for call in msg.tool_calls:
            lines.append(f"[{speaker} -> tool:{call.name}] {call.arguments}")
    return "\n".join(lines)


def _model_evidence(
    result: InvocationResult, round_no: int, trace_id: str,
) -> ModelInvocationEvidence:
    return ModelInvocationEvidence(
        model_id=result.model_id, round_no=round_no,
        input_tokens=result.usage.input_tokens, output_tokens=result.usage.output_tokens,
        stop_reason=result.stop_reason.value, trace_id=trace_id,
    )
