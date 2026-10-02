"""Typed, canonical MAS protocol outcome contracts.

Protocol outcomes must be typed and canonical, and must not depend on raw
model surface text (see ``docs/architecture/95-execution-harness-correction.md``).

This module provides :class:`CoordinatorOutcome` — the typed summary the
orchestrator concluded with under autonomous orchestration (ADR-0013). It is a
frozen Pydantic model that round-trips through ``.as_payload()`` so it can be
embedded in the collaboration wire payload, persisted, and replayed.

VOTE left the executed envelope in PLAN-20260809-001 WP4c (2026-09-27); its
tally, ballot record and canonicalization were deleted with it.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

PROTOCOL_OUTCOME_SCHEMA_VERSION = 1
"""Current schema version for typed protocol outcome payloads."""


class CoordinatorOutcome(BaseModel):
    """Typed coordinator-summary artifact: the orchestrator's ``conclude`` summary (ADR-0013).

    Under autonomous orchestration the producer is always the session
    orchestrator, so the artifact carries no producer id.
    """

    model_config = ConfigDict(frozen=True)

    schema_version: int = PROTOCOL_OUTCOME_SCHEMA_VERSION
    summary: str

    def as_payload(self) -> dict[str, Any]:
        """Return the collaboration wire payload dict for this outcome."""

        return {
            "schema_version": self.schema_version,
            "strategy": "coordinator_summary",
            "summary": self.summary,
        }


__all__ = [
    "PROTOCOL_OUTCOME_SCHEMA_VERSION",
    "CoordinatorOutcome",
]
