"""ModelProvider / LLMProvider — the model-access contract (S1, ADR-0010).

A ``ModelProvider`` supplies model calls and nothing else: provider/model
identity, endpoint/transport, role/profile routing, context limits, usage/cost,
and response parsing. It is deliberately separate from the execution harness.

The provider contract MUST NOT expose ``spawn_subagent``, ``compact_context``,
interaction/recovery surfaces, or harness capability declarations. Those are
execution-harness concerns; see the corrected ``ExecutionHarness`` design in
``docs/architecture/95-execution-harness-correction.md`` §F2 / Phase 1.

ModelHint vs role-route precedence (the ONE rule, ADR-0010 / F10)
-----------------------------------------------------------------
Role-route is authoritative for provider + model selection:

    route.model (if the role route pins a concrete model)
      > provider.default_model

``ModelHint`` is a coarse profile *request* (fast / balanced / powerful). It is
honored ONLY where a provider defines a hint->model map AND the route does not
pin a model, e.g. the Claude SDK provider, which has no role routes. A
route-driven provider such as ``OpenAICompatibleProvider`` therefore uses the
route-resolved model regardless of ``ModelHint``. There is no second hidden
selection axis.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from hydramind.harness.base import (
    InvocationResult,
    Message,
    ModelHint,
    StreamChunk,
    ToolSpec,
)


class ProviderRuntimeKind(StrEnum):
    """Whether a provider may contribute live acceptance evidence."""

    UNKNOWN = "unknown"
    LIVE = "live"
    REPLAY = "replay"
    UNSUPPORTED = "unsupported"


class ProviderFailureKind(StrEnum):
    """Stable provider failure categories carried across runtime boundaries."""

    CONFIGURATION = "configuration"
    TRANSPORT = "transport"
    TIMEOUT = "timeout"
    RESPONSE = "response"
    UNSUPPORTED = "unsupported"


class ProviderFailure(BaseModel):
    """Typed failure whose public fields are safe to project to trace/logs."""

    model_config = ConfigDict(frozen=True)

    provider: str
    kind: ProviderFailureKind
    operation: str = "complete"
    safe_message: str
    retryable: bool = False
    status_code: int | None = None

    def trace_payload(self) -> dict[str, object]:
        return self.model_dump(mode="json")


class ProviderInvocationError(RuntimeError):
    """Exception wrapper retaining typed provider failure semantics."""

    def __init__(self, failure: ProviderFailure) -> None:
        self.failure = failure
        super().__init__(failure.safe_message)


class ModelProvider(ABC):
    """Model-access contract. NO harness surface (no subagent/compaction/caps).

    Implementations own provider/model identity, role/profile routing, transport,
    response parsing, and usage/cost. See module docstring for the single
    ModelHint-vs-route precedence rule.
    """

    name: str
    runtime_kind: ProviderRuntimeKind = ProviderRuntimeKind.UNKNOWN

    @abstractmethod
    async def complete(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        system: str | None = None,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
        max_tokens: int | None = None,
    ) -> InvocationResult:
        """Run a single model completion turn.

        ``role`` selects the provider's role route (authoritative for
        provider+model). ``model_hint`` is honored only by providers without role
        routes that define a hint->model map (see module docstring).
        """

    @abstractmethod
    def resolve_model(
        self,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
    ) -> str:
        """Return the concrete model id this provider would call for ``role``.

        Route-pinned model wins over ``model_hint`` and over the provider default.
        """

    @abstractmethod
    def context_limit(self, role: str | None = None) -> int:
        """Return the max context tokens for the model selected for ``role``."""

    async def stream_complete(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        system: str | None = None,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
        max_tokens: int | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Yield incremental chunks followed by one terminal ``StreamChunk``.

        Providers without native streaming inherit this default fallback over
        ``complete``; streaming-capable providers override it with true SSE/wire
        deltas while preserving the exact same terminal ``InvocationResult``.
        """

        result = await self.complete(
            messages,
            tools=tools,
            system=system,
            role=role,
            model_hint=model_hint,
            max_tokens=max_tokens,
        )
        yield StreamChunk(
            delta_text=result.content,
            delta_reasoning=result.reasoning_content or "",
            final_result=result,
        )


# Public alias — both names denote the same model-access contract (ADR-0010).
LLMProvider = ModelProvider


__all__ = [
    "LLMProvider",
    "ModelProvider",
    "ProviderFailure",
    "ProviderFailureKind",
    "ProviderInvocationError",
    "ProviderRuntimeKind",
]
