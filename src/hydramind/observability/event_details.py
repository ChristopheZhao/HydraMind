"""Typed, versioned contracts for load-bearing observation-event detail.

``AgentTurnDetail`` and ``AgentMessageSentDetail`` use strict schema version 2
on the unified node-execution substrate (M3-RETIRE / D5 §4): legacy v1 TEAM and
turn fields (``interaction_id``, ``turn_index``, ``team_id``, ``topology``,
``workspace_id``) are retired. ``ToolCallStartedDetail`` remains schema version 1.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict

EVENT_DETAIL_SCHEMA_VERSION = 1
"""Schema version for v1 tool-call event-detail payloads."""

AGENT_EVENT_DETAIL_SCHEMA_VERSION: Literal[2] = 2
"""Schema version for v2 agent-execution event-detail payloads."""


class _VersionedEventDetail(BaseModel):
    """Base for v1 typed, versioned, load-bearing event-detail contracts."""

    model_config = ConfigDict(frozen=True, extra="allow")

    schema_version: int = EVENT_DETAIL_SCHEMA_VERSION

    @classmethod
    def from_event_detail(cls, detail: Mapping[str, Any]) -> Self:
        version = detail.get("schema_version", EVENT_DETAIL_SCHEMA_VERSION)
        if isinstance(version, int) and version > EVENT_DETAIL_SCHEMA_VERSION:
            raise ValueError(
                f"{cls.__name__}: unsupported event-detail schema_version "
                f"{version} (max supported {EVENT_DETAIL_SCHEMA_VERSION}); "
                "add an explicit migration before consuming newer payloads"
            )
        return cls.model_validate(dict(detail))


class _AgentEventDetailV2(BaseModel):
    """Strict v2 base for agent-execution observation event details."""

    model_config = ConfigDict(frozen=True, extra="allow")

    schema_version: Literal[2] = AGENT_EVENT_DETAIL_SCHEMA_VERSION

    @classmethod
    def from_event_detail(cls, detail: Mapping[str, Any]) -> Self:
        version = detail.get("schema_version")
        if version != AGENT_EVENT_DETAIL_SCHEMA_VERSION:
            raise ValueError(
                f"{cls.__name__}: unsupported event-detail schema_version "
                f"{version!r} (expected {AGENT_EVENT_DETAIL_SCHEMA_VERSION})"
            )
        return cls.model_validate(dict(detail))


class AgentMessageSentDetail(_AgentEventDetailV2):
    """Typed v2 contract for ``AGENT_MESSAGE_SENT`` detail consumed by memory."""

    role: str | None = None
    assignment_id: str | None = None
    delivery_authorized: bool | None = None
    content_preview: str | None = None


class AgentTurnDetail(_AgentEventDetailV2):
    """Typed v2 contract for ``AGENT_TURN_STARTED`` / ``AGENT_TURN_COMPLETED``."""

    role: str | None = None
    assignment_id: str | None = None
    delivery_authorized: bool | None = None


class ToolCallStartedDetail(_VersionedEventDetail):
    """Typed v1 contract for ``TOOL_CALL_STARTED`` detail consumed by memory."""

    tool_name: str | None = None
    round: int | None = None
    tool_call_id: str | None = None


__all__ = [
    "AGENT_EVENT_DETAIL_SCHEMA_VERSION",
    "EVENT_DETAIL_SCHEMA_VERSION",
    "AgentMessageSentDetail",
    "AgentTurnDetail",
    "ToolCallStartedDetail",
]
