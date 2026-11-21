"""Trace event schema and artifact observer tests."""

from __future__ import annotations

import json

import pytest

from hydramind.observability import (
    Emitter,
    JsonlObserver,
    ListObserver,
    ObservationEvent,
    ObservationEventKind,
    redact_value,
    redacted_tool_result_preview,
)


def test_observation_event_carries_trace_correlation() -> None:
    event = ObservationEvent(
        kind=ObservationEventKind.MODEL_INVOKE_COMPLETED,
        session_id="sess-1",
        node_key="plan",
        trace_id="trace-1",
        execution_id="exec-1",
        source="orchestration",
        detail={"tool_call_count": 1},
    )

    assert event.event_id.startswith("evt-")
    assert event.trace_id == "trace-1"
    assert event.execution_id == "exec-1"
    assert event.source == "orchestration"


def test_redaction_masks_secret_like_keys_and_urls() -> None:
    payload = {
        "api_key": "secret",
        "nested": {"access_token": "token", "url": "https://example.com/a"},
        "items": [{"password": "p"}],
    }

    assert redact_value(payload) == {
        "api_key": "<redacted>",
        "nested": {"access_token": "<redacted>", "url": "<redacted-url>"},
        "items": [{"password": "<redacted>"}],
    }


def test_tool_result_preview_redacts_json_payloads() -> None:
    content = json.dumps(
        {
            "tool": "image.generate",
            "success": True,
            "result": {
                "image_url": "https://example.com/image.png?signature=secret",
                "payload": "A" * 120,
            },
            "metadata": {"authorization": "Bearer live-secret", "provider": "doubao"},
        }
    )

    preview = redacted_tool_result_preview(content)

    assert preview["content_json"] is True
    assert preview["content_redacted"] is True
    assert preview["content_keys"] == ["metadata", "result", "success", "tool"]
    assert "live-secret" not in preview["content_preview"]
    assert "signature=secret" not in preview["content_preview"]
    assert "A" * 96 not in preview["content_preview"]
    assert "<redacted-url>" in preview["content_preview"]
    assert "<redacted-payload>" in preview["content_preview"]


def test_tool_result_preview_redacts_non_json_text() -> None:
    content = (
        "download https://example.com/file?token=secret "
        "with bearer Bearer abc.def "
        f"and payload {'B' * 120}"
    )

    preview = redacted_tool_result_preview(content)

    assert preview["content_json"] is False
    assert preview["content_redacted"] is True
    assert "token=secret" not in preview["content_preview"]
    assert "abc.def" not in preview["content_preview"]
    assert "B" * 96 not in preview["content_preview"]
    assert "<redacted-url>" in preview["content_preview"]


@pytest.mark.asyncio
async def test_jsonl_observer_writes_trace_artifact(tmp_path) -> None:
    path = tmp_path / "trace.jsonl"
    list_observer = ListObserver()
    emitter = Emitter([JsonlObserver(path), list_observer])

    await emitter.emit(
        ObservationEvent(
            kind=ObservationEventKind.TOOL_CALL_STARTED,
            session_id="sess-1",
            node_key="plan",
            trace_id="trace-1",
            execution_id="exec-1",
            detail={"tool_name": "artifact.write_json"},
        )
    )

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    loaded = json.loads(lines[0])
    assert loaded["kind"] == "tool_call_started"
    assert loaded["trace_id"] == "trace-1"
    assert list_observer.kinds() == ["tool_call_started"]


def test_redaction_preserves_numeric_token_usage_but_masks_secret_tokens() -> None:
    payload = {
        "usage": {
            "input_tokens": 120,
            "output_tokens": 45,
            "cache_creation_input_tokens": 10,
            "cache_read_input_tokens": 20,
            "total_tokens": 165,
        },
        "max_tokens": 2048,
        "access_token": "secret-access",
        "lease_token": "lease-abc",
        "fake_string_input_tokens": "should-redact",
        "input_tokens": "secret-string-in-usage-key",
        "output_tokens": True,
    }
    redacted = redact_value(payload)
    assert redacted["usage"] == {
        "input_tokens": 120,
        "output_tokens": 45,
        "cache_creation_input_tokens": 10,
        "cache_read_input_tokens": 20,
        "total_tokens": 165,
    }
    assert redacted["max_tokens"] == 2048
    assert redacted["access_token"] == "<redacted>"
    assert redacted["lease_token"] == "<redacted>"
    assert redacted["fake_string_input_tokens"] == "<redacted>"
    assert redacted["input_tokens"] == "<redacted>"
    assert redacted["output_tokens"] == "<redacted>"


@pytest.mark.asyncio
async def test_jsonl_observer_and_trace_summary_preserve_usage_and_tolerate_redacted_legacy(
    tmp_path,
) -> None:
    from hydramind.trace_console import load_trace, summarize_session

    path = tmp_path / "usage-trace.jsonl"
    emitter = Emitter([JsonlObserver(path)])
    await emitter.emit(
        ObservationEvent(
            kind=ObservationEventKind.MODEL_INVOKE_COMPLETED,
            session_id="sess-usage",
            node_key="work",
            detail={
                "model_id": "glm-5.1",
                "usage": {"input_tokens": 300, "output_tokens": 75},
                "lease_token": "sensitive-lease",
            },
        )
    )
    # Also append a legacy line whose token counts were previously redacted.
    legacy = ObservationEvent(
        kind=ObservationEventKind.MODEL_INVOKE_COMPLETED,
        session_id="sess-usage",
        node_key="work",
        detail={"usage": {"input_tokens": "<redacted>", "output_tokens": "<redacted>"}},
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write(legacy.model_dump_json() + "\n")

    loaded = load_trace(path)
    assert loaded.parse_errors == []
    assert loaded.events[0].detail["lease_token"] == "<redacted>"
    summary = summarize_session("sess-usage", loaded.events)
    assert summary.model_invocation_count == 2
    assert summary.input_tokens == 300
    assert summary.output_tokens == 75
