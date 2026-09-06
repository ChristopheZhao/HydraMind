"""OpenAI-compatible model provider (DeepSeek/Kimi/GLM).

``OpenAICompatibleProvider`` implements the ``ModelProvider`` contract: it owns
the ``ModelRouter``, transport, ``/chat/completions`` serialization, response
parsing, and usage/model-id extraction. It carries NO harness surface.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from typing import Any, TypeAlias

from hydramind.harness.base import InvocationResult, Message, ModelHint, ToolSpec
from hydramind.harness.openai_compatible_support import (
    chat_completions_url,
    parse_completion,
    provider_tool_name_map,
    reverse_tool_name_map,
    to_openai_messages,
    tool_to_openai,
)
from hydramind.harness.provider import (
    ModelProvider,
    ProviderFailure,
    ProviderFailureKind,
    ProviderInvocationError,
    ProviderRuntimeKind,
)
from hydramind.harness.routing import ModelRouter, ResolvedRoute
from hydramind.observability.redaction import redact_text

ChatTransport: TypeAlias = Callable[
    [str, dict[str, str], dict[str, Any], float],
    Awaitable[dict[str, Any]],
]


class _HTTPTransportError(RuntimeError):
    """Raw HTTP transport failure before route-owned public projection."""

    def __init__(self, *, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"OpenAI-compatible API error {status_code}")


class _ResponseDecodeError(ValueError):
    """A received response body cannot represent a completion object."""


class OpenAICompatibleProvider(ModelProvider):
    """ModelProvider over OpenAI-compatible ``/chat/completions`` APIs.

    Owns the ``ModelRouter`` and all transport/serialization/parse logic. The
    route-resolved model is authoritative; ``model_hint`` is ignored here because
    role routes already pin provider+model (see ``provider.py`` for the rule).
    """

    name = "openai-compatible"
    runtime_kind = ProviderRuntimeKind.LIVE

    def __init__(
        self,
        *,
        router: ModelRouter | None = None,
        transport: ChatTransport | None = None,
    ) -> None:
        self._router = router or ModelRouter.from_env()
        self._transport = transport or _default_transport
        # An injected transport is a deterministic test/plumbing seam.  It may
        # exercise the provider contract but cannot contribute live evidence.
        self.runtime_kind = (
            ProviderRuntimeKind.LIVE if transport is None else ProviderRuntimeKind.UNKNOWN
        )

    @property
    def router(self) -> ModelRouter:
        return self._router

    def resolve_model(
        self,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
    ) -> str:
        # Route is authoritative: route.model (pinned) > provider.default_model.
        # model_hint is intentionally unused — no second selection axis (F10).
        del model_hint
        return self._router.resolve(role).model

    def context_limit(self, role: str | None = None) -> int:
        return self._router.resolve(role).provider.max_context_tokens

    @property
    def max_context_tokens(self) -> int:
        return max(
            (p.max_context_tokens for p in self._router.providers.values()),
            default=128_000,
        )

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
        del model_hint  # route-authoritative; see provider.py precedence rule
        route = self._router.resolve(role)
        if not route.api_key:
            raise ProviderInvocationError(
                ProviderFailure(
                    provider=route.provider.name,
                    kind=ProviderFailureKind.CONFIGURATION,
                    safe_message=(
                        f"missing API key for provider {route.provider.name!r}; "
                        f"set {route.provider.api_key_env}"
                    ),
                )
            )
        tool_name_map = provider_tool_name_map(tools or [])
        payload = self._build_payload(
            messages=messages,
            route=route,
            tools=tools,
            system=system,
            max_tokens=max_tokens,
            tool_name_map=tool_name_map,
        )
        endpoint = chat_completions_url(route.provider.base_url)
        headers = {
            "Authorization": f"Bearer {route.api_key}",
            "Content-Type": "application/json",
        }
        try:
            raw = await self._transport(endpoint, headers, payload, route.provider.timeout_seconds)
        except _HTTPTransportError as exc:
            raise ProviderInvocationError(
                ProviderFailure(
                    provider=route.provider.name,
                    kind=ProviderFailureKind.TRANSPORT,
                    safe_message=redact_text(
                        f"OpenAI-compatible API error {exc.status_code}: {exc.detail}"
                    ),
                    retryable=exc.status_code >= 500 or exc.status_code == 429,
                    status_code=exc.status_code,
                )
            ) from exc
        except ProviderInvocationError:
            raise
        except _ResponseDecodeError as exc:
            raise ProviderInvocationError(
                ProviderFailure(
                    provider=route.provider.name,
                    kind=ProviderFailureKind.RESPONSE,
                    safe_message=str(exc),
                )
            ) from exc
        except Exception as exc:
            kind = (
                ProviderFailureKind.TIMEOUT
                if isinstance(exc, TimeoutError)
                else ProviderFailureKind.TRANSPORT
            )
            raise ProviderInvocationError(
                ProviderFailure(
                    provider=route.provider.name,
                    kind=kind,
                    safe_message=redact_text(str(exc) or type(exc).__name__),
                    retryable=True,
                )
            ) from exc
        try:
            return parse_completion(
                raw,
                provider=route.provider.name,
                tool_name_map=reverse_tool_name_map(tool_name_map),
            )
        except Exception as exc:
            raise ProviderInvocationError(
                ProviderFailure(
                    provider=route.provider.name,
                    kind=ProviderFailureKind.RESPONSE,
                    safe_message=redact_text(str(exc) or type(exc).__name__),
                )
            ) from exc

    @staticmethod
    def _build_payload(
        *,
        messages: list[Message],
        route: ResolvedRoute,
        tools: list[ToolSpec] | None,
        system: str | None,
        max_tokens: int | None,
        tool_name_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        names = tool_name_map or {}
        payload: dict[str, Any] = {
            "model": route.model,
            "messages": to_openai_messages(
                messages,
                system=system,
                tool_name_map=names,
            ),
            "stream": False,
        }
        effective_max_tokens = max_tokens or route.max_tokens
        if effective_max_tokens is not None:
            payload["max_tokens"] = effective_max_tokens
        if route.temperature is not None:
            payload["temperature"] = route.temperature
        if tools:
            payload["tools"] = [tool_to_openai(t, tool_name=names[t.name]) for t in tools]
            payload["tool_choice"] = "auto"
        if route.thinking and not tools:
            payload["thinking"] = {"type": "enabled"}
        if route.reasoning_effort and not tools:
            payload["reasoning_effort"] = route.reasoning_effort
        return payload


async def _default_transport(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_post_json_sync, url, headers, payload, timeout),
            timeout=timeout,
        )
    except TimeoutError as exc:
        raise TimeoutError(f"OpenAI-compatible API request timed out after {timeout:g}s") from exc


def _post_json_sync(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_body = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise _HTTPTransportError(status_code=exc.code, detail=detail) from exc
    try:
        raw = response_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _ResponseDecodeError("completion response body is not valid UTF-8") from exc
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise _ResponseDecodeError("completion response body is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise _ResponseDecodeError("completion response body must be a JSON object")
    return parsed
