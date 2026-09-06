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


__all__ = [
    "chat_completions_url",
    "parse_completion",
    "provider_tool_name_map",
    "reasoning_content",
    "reverse_tool_name_map",
    "to_openai_messages",
    "tool_to_openai",
]
