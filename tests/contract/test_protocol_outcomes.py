"""Typed, canonical protocol outcome contracts (``hydramind.mas.protocol_outcomes``).

The coordinator summary is typed, frozen and replayable through ``as_payload``.
VOTE left the executed envelope in PLAN-20260809-001 WP4c (2026-09-27): the
tally, per-voter record and canonicalization surface are gone, not deprecated.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

import hydramind.mas.protocol_outcomes as protocol_outcomes
from hydramind.mas import PROTOCOL_OUTCOME_SCHEMA_VERSION, CoordinatorOutcome


def test_coordinator_outcome_is_frozen_and_round_trips() -> None:
    outcome = CoordinatorOutcome(summary="final answer")

    with pytest.raises(ValidationError):
        outcome.summary = "changed"  # type: ignore[misc]

    payload = outcome.as_payload()
    assert payload == {
        "schema_version": outcome.schema_version,
        "strategy": "coordinator_summary",
        "summary": "final answer",
    }
    assert outcome.schema_version == PROTOCOL_OUTCOME_SCHEMA_VERSION


def test_vote_outcome_surface_is_gone() -> None:
    # WP4c: no vote-only contract survives — neither in the module nor in the
    # ``hydramind.mas`` public API. The enum values (``CollaborationMode.VOTE``,
    # ``AggregationStrategy.VOTE``, ``ArbitrationStrategy.MAJORITY``) stay in
    # ``hydramind.mas.contracts`` so a declaration can be named and rejected.
    import hydramind.mas as mas

    for name in (
        "VoteOutcome",
        "MemberVoteRecord",
        "build_vote_outcome",
        "member_vote_record",
        "canonicalize_vote",
    ):
        assert not hasattr(protocol_outcomes, name), name
        assert not hasattr(mas, name), name
        assert name not in mas.__all__, name
    assert protocol_outcomes.__all__ == ["PROTOCOL_OUTCOME_SCHEMA_VERSION", "CoordinatorOutcome"]
