"""P4 provider streaming (stream_complete) and honest ClaudeAgentSDKProvider tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from hydramind.harness import (
    Message,
    MessageRole,
    OpenAICompatibleProvider,
    ProviderFailureKind,
    ProviderInvocationError,
    ProviderRuntimeKind,
    StopReason,
    ToolSpec,
)
from hydramind.harness.claude_sdk import ClaudeAgentSDKProvider
from hydramind.harness.openai_compatible_support import parse_sse_data_line
from hydramind.harness.routing import ModelRouter
from hydramind.testing import MockProvider, ScriptedTurn


def _env() -> dict[str, str]:
    return {
        "DEEPSEEK_API_KEY": "ds-key",
        "DEEPSEEK_MODEL": "deepseek-v4-pro",
        "KIMI_API_KEY": "kimi-key",
        "KIMI_MODEL": "kimi-k2.6",
        "GLM_API_KEY": "glm-key",
        "GLM_MODEL": "glm-5.1",
    }


def test_parse_sse_data_line_handles_comments_done_and_errors() -> None:
    assert parse_sse_data_line("") is None
    assert parse_sse_data_line(": keep-alive") is None
    assert parse_sse_data_line("data: [DONE]") is None
    assert parse_sse_data_line('data: {"id": "1"}') == {"id": "1"}
    with pytest.raises(ValueError, match="valid JSON"):
        parse_sse_data_line("data: {broken")


@pytest.mark.asyncio
async def test_openai_compatible_stream_complete_yields_deltas_and_final_result() -> None:
    captured_payloads: list[dict[str, Any]] = []

    async def fake_stream_transport(
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: float,
    ) -> AsyncIterator[dict[str, Any]]:
        del url, headers, timeout
        captured_payloads.append(payload)
        yield {
            "model": "deepseek-v4-pro",
            "choices": [{"delta": {"reasoning_content": "think "}, "finish_reason": None}],
        }
        yield {
            "model": "deepseek-v4-pro",
            "choices": [{"delta": {"content": "Hello "}, "finish_reason": None}],
        }
        yield {
            "model": "deepseek-v4-pro",
            "choices": [{"delta": {"content": "world!"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
        }

    provider = OpenAICompatibleProvider(
        router=ModelRouter.from_env(_env()),
        stream_transport=fake_stream_transport,
    )
    # S1: injected stream transport must not claim LIVE runtime_kind.
    assert provider.runtime_kind is ProviderRuntimeKind.UNKNOWN

    chunks = [
        chunk
        async for chunk in provider.stream_complete(
            [Message(role=MessageRole.USER, content="greet")],
            role="orchestrator",
        )
    ]

    assert captured_payloads[0]["stream"] is True
    assert captured_payloads[0]["stream_options"] == {"include_usage": True}
    assert [c.delta_reasoning for c in chunks if c.delta_reasoning] == ["think "]
    assert [c.delta_text for c in chunks if c.delta_text] == ["Hello ", "world!"]
    assert chunks[-1].is_final is True
    final = chunks[-1].final_result
    assert final is not None
    assert final.content == "Hello world!"
    assert final.reasoning_content == "think "
    assert final.stop_reason is StopReason.END_TURN
    assert final.usage.input_tokens == 12
    assert final.usage.output_tokens == 7
    assert final.model_id == "deepseek-v4-pro"


@pytest.mark.asyncio
async def test_openai_compatible_stream_complete_assembles_dotted_tool_call_deltas() -> None:
    async def fake_stream_transport(
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: float,
    ) -> AsyncIterator[dict[str, Any]]:
        del url, headers, payload, timeout
        yield {
            "model": "glm-5.1",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "type": "function",
                                "function": {"name": "search_web", "arguments": '{"query": '},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ],
        }
        yield {
            "model": "glm-5.1",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {"arguments": '"HydraMind"}'},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        }

    provider = OpenAICompatibleProvider(
        router=ModelRouter.from_env(_env()),
        stream_transport=fake_stream_transport,
    )
    chunks = [
        chunk
        async for chunk in provider.stream_complete(
            [Message(role=MessageRole.USER, content="search")],
            role="executor",
            tools=[ToolSpec(name="search.web", description="web search", input_schema={})],
        )
    ]
    final = chunks[-1].final_result
    assert final is not None
    assert final.stop_reason is StopReason.TOOL_USE
    assert len(final.tool_calls) == 1
    assert final.tool_calls[0].name == "search.web"
    assert final.tool_calls[0].arguments == {"query": "HydraMind"}


@pytest.mark.asyncio
async def test_default_model_provider_stream_complete_falls_back_to_complete() -> None:
    provider = MockProvider(scripted=[ScriptedTurn(content="streamed fallback")])
    chunks = [
        chunk
        async for chunk in provider.stream_complete(
            [Message(role=MessageRole.USER, content="hi")]
        )
    ]
    assert len(chunks) == 1
    assert chunks[0].is_final is True
    assert chunks[0].delta_text == "streamed fallback"
    assert chunks[0].final_result is not None
    assert chunks[0].final_result.content == "streamed fallback"


@pytest.mark.asyncio
async def test_claude_sdk_provider_fails_closed_on_tools_and_redacts_sdk_errors() -> None:
    provider = ClaudeAgentSDKProvider()
    with pytest.raises(ProviderInvocationError) as tool_exc:
        await provider.complete(
            [Message(role=MessageRole.USER, content="use tool")],
            tools=[ToolSpec(name="time.now", description="time", input_schema={})],
        )
    assert tool_exc.value.failure.kind is ProviderFailureKind.UNSUPPORTED

    class _FailingSdk:
        async def query(self, *, prompt: str) -> AsyncIterator[str]:
            del prompt
            if False:  # pragma: no cover
                yield ""
            raise RuntimeError("boom api_key=sk-secret-value-123")

    provider._sdk = _FailingSdk()
    with pytest.raises(ProviderInvocationError) as err_exc:
        await provider.complete([Message(role=MessageRole.USER, content="hello")])
    assert err_exc.value.failure.kind is ProviderFailureKind.TRANSPORT
    assert "sk-secret-value-123" not in err_exc.value.failure.safe_message


@pytest.mark.asyncio
async def test_default_stream_transport_unblocks_on_early_break_and_eager_stream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading

    from hydramind.harness.openai_compatible import _default_stream_transport

    closed_event = threading.Event()

    class _BlockingStreamResponse:
        def __init__(self) -> None:
            self._sent = 0

        def __enter__(self) -> _BlockingStreamResponse:
            return self

        def __exit__(self, *_: object) -> None:
            self.close()

        def close(self) -> None:
            closed_event.set()

        def __iter__(self) -> _BlockingStreamResponse:
            return self

        def __next__(self) -> bytes:
            if self._sent == 0:
                self._sent += 1
                return b'data: {"choices":[{"delta":{"content":"first"}}]}\n'
            # Simulate a stalled upstream socket until close() is called.
            closed_event.wait(timeout=5.0)
            raise StopIteration

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=None: _BlockingStreamResponse(),
    )

    received: list[dict[str, Any]] = []
    stream = _default_stream_transport("https://example.invalid/v1/chat/completions", {}, {}, 5.0)
    async for chunk in stream:
        received.append(chunk)
        break
    await asyncio.wait_for(stream.aclose(), timeout=1.0)
    assert len(received) == 1
    assert closed_event.is_set()

    # Mid-stream error payload fails eagerly without waiting for stream end.
    async def _error_stream(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> AsyncIterator[dict[str, Any]]:
        del url, headers, payload, timeout
        yield {"error": {"message": "upstream rate limit api_key=sk-leak-999"}}
        raise AssertionError("should have failed eagerly before second chunk")

    provider = OpenAICompatibleProvider(
        router=ModelRouter.from_env(_env()), stream_transport=_error_stream
    )
    with pytest.raises(ProviderInvocationError) as exc_info:
        async for _ in provider.stream_complete(
            [Message(role=MessageRole.USER, content="hi")]
        ):
            pass
    assert exc_info.value.failure.kind is ProviderFailureKind.RESPONSE
    assert "sk-leak-999" not in exc_info.value.failure.safe_message
