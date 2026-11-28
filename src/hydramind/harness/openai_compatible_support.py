"""OpenAI-compatible wire payload and response helpers."""

from __future__ import annotations

import json
import re
from typing import Any

from hydramind.harness.base import (
    InvocationResult,
    Message,
    StopReason,
    ToolCall,
    ToolSpec,
    Usage,
)


def chat_completions_url(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith("/chat/completions"):
        return stripped
    return f"{stripped}/chat/completions"


def to_openai_messages(
    messages: list[Message],
    *,
    system: str | None,
    tool_name_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    names = tool_name_map or {}
    if system:
        out.append({"role": "system", "content": system})
    for message in messages:
        if message.tool_results:
            for result in message.tool_results:
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": result.tool_call_id,
                        "content": result.content,
                    }
                )
            continue
        item: dict[str, Any] = {"role": message.role.value, "content": message.content}
        if message.name:
            item["name"] = message.name
        if message.tool_calls:
            item["content"] = ""
            if message.reasoning_content:
                item["reasoning_content"] = message.reasoning_content
            item["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": names.get(call.name, provider_tool_name(call.name)),
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for call in message.tool_calls
            ]
        out.append(item)
    return out


def tool_to_openai(tool: ToolSpec, *, tool_name: str | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool_name or provider_tool_name(tool.name),
            "description": tool.description,
            "parameters": tool.input_schema
            or {"type": "object", "properties": {}, "additionalProperties": True},
        },
    }


def parse_completion(
    raw: dict[str, Any],
    *,
    provider: str,
    tool_name_map: dict[str, str] | None = None,
) -> InvocationResult:
    if not isinstance(raw, dict):
        raise ValueError("completion response must be an object")
    if raw.get("error") is not None:
        raise ValueError("completion response contains an error")
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("completion response requires a non-empty choices array")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ValueError("completion choice must be an object")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ValueError("completion message must be an object")
    if "role" in message and message["role"] != "assistant":
        raise ValueError("completion message role must be assistant")
    names = tool_name_map or {}
    raw_calls = message.get("tool_calls")
    if raw_calls is not None and not isinstance(raw_calls, list):
        raise ValueError("completion tool_calls must be an array")
    tool_calls = tuple(parse_tool_call(c, tool_name_map=names) for c in raw_calls or ())
    if len({call.id for call in tool_calls}) != len(tool_calls):
        raise ValueError("completion tool call IDs must be unique")
    finish_reason = choice.get("finish_reason")
    if not isinstance(finish_reason, str):
        raise ValueError("completion finish_reason must be a supported string")
    stop_reason = map_stop_reason(finish_reason, tool_calls)
    content = _optional_response_text(message.get("content"), field="content")
    reasoning = _optional_response_text(message.get("reasoning_content"), field="reasoning_content")
    if not content.strip() and not tool_calls:
        raise ValueError("completion requires final content or valid tool calls")
    model = _optional_response_text(raw.get("model"), field="model")
    usage = raw.get("usage")
    if usage is not None and not isinstance(usage, dict):
        raise ValueError("completion usage must be an object")
    return InvocationResult(
        provider_id=provider,
        content=content,
        tool_calls=tool_calls,
        stop_reason=stop_reason,
        usage=parse_usage(usage or {}),
        model_id=model,
        reasoning_content=reasoning or None,
        raw={
            "provider": provider,
            "response": raw,
        },
    )


def _optional_response_text(value: Any, *, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"completion {field} must be a string or null")
    return value


def reasoning_content(result: InvocationResult) -> str | None:
    value = result.reasoning_content
    return value if isinstance(value, str) and value else None


def parse_tool_call(
    raw: dict[str, Any],
    *,
    tool_name_map: dict[str, str] | None = None,
) -> ToolCall:
    if not isinstance(raw, dict) or raw.get("type") != "function":
        raise ValueError("completion tool call must be a function object")
    call_id = raw.get("id")
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError("completion tool call requires a non-empty string id")
    function = raw.get("function")
    if not isinstance(function, dict):
        raise ValueError("completion tool function must be an object")
    provider_name = function.get("name")
    if not isinstance(provider_name, str) or not provider_name.strip():
        raise ValueError("completion tool function requires a non-empty string name")
    args = function.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError as exc:
            raise ValueError("completion tool arguments must be valid JSON") from exc
    if not isinstance(args, dict):
        raise ValueError("completion tool arguments must be a JSON object")
    try:
        json.dumps(args, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("completion tool arguments must contain valid finite JSON values") from exc
    internal_name = (tool_name_map or {}).get(provider_name, provider_name)
    return ToolCall(
        id=call_id,
        name=internal_name,
        arguments=args,
    )


_OPENAI_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def provider_tool_name_map(tools: list[ToolSpec]) -> dict[str, str]:
    used: set[str] = set()
    names: dict[str, str] = {}
    for tool in tools:
        candidate = provider_tool_name(tool.name)
        unique = candidate
        suffix = 2
        while unique in used:
            unique = f"{candidate}_{suffix}"
            suffix += 1
        used.add(unique)
        names[tool.name] = unique
    return names


def reverse_tool_name_map(names: dict[str, str]) -> dict[str, str]:
    return {provider_name: internal_name for internal_name, provider_name in names.items()}


def provider_tool_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_")
    if not cleaned:
        cleaned = "tool"
    if cleaned[0].isdigit():
        cleaned = f"tool_{cleaned}"
    if _OPENAI_TOOL_NAME_RE.fullmatch(cleaned):
        return cleaned
    return "tool"


def map_stop_reason(finish_reason: str, tool_calls: tuple[ToolCall, ...]) -> StopReason:
    if finish_reason == "length":
        raise ValueError("completion is incomplete because the token limit was reached")
    if finish_reason in {"stop", "end_turn"}:
        if tool_calls:
            raise ValueError("completion stop reason conflicts with tool calls")
        return StopReason.END_TURN
    if finish_reason == "tool_calls" and tool_calls:
        return StopReason.TOOL_USE
    raise ValueError("completion finish reason is unsupported or inconsistent")


def parse_usage(raw: dict[str, Any]) -> Usage:
    try:
        return Usage(
            input_tokens=int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0),
            output_tokens=int(raw.get("completion_tokens") or raw.get("output_tokens") or 0),
            cache_creation_input_tokens=int(raw.get("cache_creation_input_tokens") or 0),
            cache_read_input_tokens=int(raw.get("cache_read_input_tokens") or 0),
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("completion usage token counts must be valid integers") from exc


def parse_sse_data_line(line: str) -> dict[str, Any] | None:
    """Parse one SSE line into a JSON chunk object, or ``None`` for comments/DONE."""

    stripped = line.strip()
    if not stripped or stripped.startswith(":") or not stripped.startswith("data:"):
        return None
    payload = stripped[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        parsed = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise ValueError("stream chunk payload is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("stream chunk payload must be a JSON object")
    return parsed


def extract_stream_delta(chunk: dict[str, Any]) -> tuple[str, str]:
    """Extract ``(delta_text, delta_reasoning)`` from one OpenAI-compatible SSE chunk."""

    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", ""
    first = choices[0]
    if not isinstance(first, dict):
        return "", ""
    delta = first.get("delta")
    if not isinstance(delta, dict):
        return "", ""
    text = delta.get("content")
    reasoning = delta.get("reasoning_content")
    return (
        text if isinstance(text, str) else "",
        reasoning if isinstance(reasoning, str) else "",
    )


def assemble_stream_completion(
    chunks: list[dict[str, Any]],
    *,
    provider: str,
    tool_name_map: dict[str, str] | None = None,
) -> InvocationResult:
    """Fold SSE chunks into a canonical completion dict and validate via ``parse_completion``."""

    if not chunks:
        raise ValueError("stream completed with no chunks")
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_by_index: dict[int, dict[str, Any]] = {}
    finish_reason: str | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None

    for chunk in chunks:
        if chunk.get("error") is not None:
            raise ValueError("stream chunk contains an error")
        raw_model = chunk.get("model")
        if isinstance(raw_model, str) and raw_model:
            model = raw_model
        raw_usage = chunk.get("usage")
        if isinstance(raw_usage, dict):
            usage = raw_usage
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            raise ValueError("stream choice must be an object")
        raw_finish = choice.get("finish_reason")
        if isinstance(raw_finish, str) and raw_finish:
            finish_reason = raw_finish
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        delta_content = delta.get("content")
        if isinstance(delta_content, str):
            content_parts.append(delta_content)
        delta_reasoning = delta.get("reasoning_content")
        if isinstance(delta_reasoning, str):
            reasoning_parts.append(delta_reasoning)
        delta_calls = delta.get("tool_calls")
        if delta_calls is not None:
            if not isinstance(delta_calls, list):
                raise ValueError("stream delta tool_calls must be an array")
            for pos, raw_call in enumerate(delta_calls):
                if not isinstance(raw_call, dict):
                    raise ValueError("stream delta tool call must be an object")
                index = raw_call.get("index", pos)
                if not isinstance(index, int) or isinstance(index, bool) or index < 0:
                    raise ValueError("stream delta tool call index must be a non-negative integer")
                acc = tool_calls_by_index.setdefault(
                    index,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if isinstance(raw_call.get("id"), str) and raw_call["id"]:
                    acc["id"] = raw_call["id"]
                if isinstance(raw_call.get("type"), str) and raw_call["type"]:
                    acc["type"] = raw_call["type"]
                fn = raw_call.get("function")
                if isinstance(fn, dict):
                    if isinstance(fn.get("name"), str):
                        acc["function"]["name"] += fn["name"]
                    if isinstance(fn.get("arguments"), str):
                        acc["function"]["arguments"] += fn["arguments"]

    message: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts),
    }
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls_by_index:
        message["tool_calls"] = [
            tool_calls_by_index[idx] for idx in sorted(tool_calls_by_index)
        ]
    assembled: dict[str, Any] = {
        "model": model or "",
        "choices": [
            {
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        assembled["usage"] = usage
    return parse_completion(
        assembled,
        provider=provider,
        tool_name_map=tool_name_map,
    )


__all__ = [
    "assemble_stream_completion",
    "chat_completions_url",
    "extract_stream_delta",
    "parse_completion",
    "parse_sse_data_line",
    "provider_tool_name_map",
    "reasoning_content",
    "reverse_tool_name_map",
    "to_openai_messages",
    "tool_to_openai",
]
