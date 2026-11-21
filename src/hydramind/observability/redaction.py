"""Redaction helpers for trace-safe observability payloads."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

_SECRET_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
)
_NON_SECRET_TOKEN_COUNT_KEYS = frozenset(
    {
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "completion_tokens",
        "input_tokens",
        "max_context_tokens",
        "max_tokens",
        "output_tokens",
        "prompt_tokens",
        "tokens_after",
        "tokens_before",
        "total_tokens",
    }
)

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"(?P<key>"
    r'\"[^\"]*(?:api[_-]?key|authorization|password|secret|token)[^\"]*\"'
    r"|'[^']*(?:api[_-]?key|authorization|password|secret|token)[^']*'"
    r"|[A-Za-z0-9_.-]*(?:api[_-]?key|authorization|password|secret|token)"
    r"[A-Za-z0-9_.-]*"
    r")"
    r"(?![A-Za-z0-9_])\s*[:=]\s*"
    r"(?P<value>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;}\]]+)"
)
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9._~+/=-]{96,}\b")


def _is_secret_key(lowered_key: str, item: Any) -> bool:
    if (
        lowered_key in _NON_SECRET_TOKEN_COUNT_KEYS
        and isinstance(item, int)
        and not isinstance(item, bool)
    ):
        return False
    return any(part in lowered_key for part in _SECRET_KEY_PARTS)


def redact_value(value: Any) -> Any:
    """Return a JSON-like value safe enough for local trace artifacts."""

    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            lowered = text_key.lower()
            if _is_secret_key(lowered, item):
                redacted[text_key] = "<redacted>"
            else:
                redacted[text_key] = redact_value(item)
        return redacted
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            return "<redacted-url>"
        if _looks_like_large_payload(value):
            return "<redacted-payload>"
        return value
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return [redact_value(item) for item in value]
    return value


def compact_text(value: str | None, *, limit: int = 160) -> str:
    if not value:
        return ""
    text = value.replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


def redact_text(value: str) -> str:
    """Redact sensitive substrings from non-JSON trace previews."""

    # Provider errors frequently embed a complete JSON response body. Parse the
    # structured form first so short quoted credentials are handled by the same
    # key policy as JSONL/log projections. Scalar JSON falls through to avoid
    # recursive string parsing in ``redact_projection_value``.
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, (Mapping, list, tuple)):
        return json.dumps(
            redact_projection_value(parsed),
            ensure_ascii=False,
            sort_keys=True,
        )

    redacted = _URL_RE.sub("<redacted-url>", value)
    redacted = _BEARER_RE.sub("Bearer <redacted>", redacted)
    redacted = _SECRET_ASSIGNMENT_RE.sub(
        lambda match: f"{match.group('key')}=<redacted>", redacted
    )
    return _LONG_TOKEN_RE.sub(_redact_large_token, redacted)


def redact_projection_value(value: Any) -> Any:
    """Redact an external trace/log projection without changing runtime data."""

    if isinstance(value, Mapping):
        projected: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            lowered = text_key.lower()
            if _is_secret_key(lowered, item):
                projected[text_key] = "<redacted>"
            else:
                projected[text_key] = redact_projection_value(item)
        return projected
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            return "<redacted-url>"
        if _looks_like_large_payload(value):
            return "<redacted-payload>"
        return redact_text(value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return [redact_projection_value(item) for item in value]
    return value


def redacted_tool_result_preview(
    content: str,
    *,
    limit: int = 160,
) -> dict[str, Any]:
    """Build a trace-safe summary for a ToolResultBlock content string."""

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        safe_text = redact_text(content)
        return {
            "content_preview": compact_text(safe_text, limit=limit),
            "content_json": False,
            "content_redacted": safe_text != content,
        }

    redacted = redact_value(parsed)
    serialized = json.dumps(redacted, ensure_ascii=False, sort_keys=True)
    preview: dict[str, Any] = {
        "content_preview": compact_text(serialized, limit=limit),
        "content_json": True,
        "content_redacted": redacted != parsed,
    }
    if isinstance(redacted, Mapping):
        preview["content_keys"] = sorted(str(key) for key in redacted)
    return preview


def _looks_like_large_payload(value: str) -> bool:
    return len(value) >= 96 and _LONG_TOKEN_RE.fullmatch(value) is not None


def _redact_large_token(match: re.Match[str]) -> str:
    text = match.group(0)
    if len(text) >= 96:
        return "<redacted-payload>"
    return text
