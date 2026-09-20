"""Native team interaction runtime boundary tests."""

from __future__ import annotations

import json

import pytest

from hydramind.control.interaction_state import durable_message_id
from hydramind.harness import MessageRole
from hydramind.mas import AgentSpec, SharedWorkspace, TeamSpec
from hydramind.observability.event_details import EVENT_DETAIL_SCHEMA_VERSION
from hydramind.orchestration.collaboration_runtime import (
    NativeTeamInteractionRuntime,
    RecordedDecision,
)
from tests.orchestration.plan001_wp0r_support import assignment, conclude


def test_pipeline_runtime_threads_prior_output_as_seed_message() -> None:
    team = TeamSpec(
        id="pipeline-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol={"topology": "pipeline"},
    )
    runtime = NativeTeamInteractionRuntime(team=team, interaction_id="interaction-exec")

    first = runtime.next_turn()
    assert first is not None
    assert first.member.id == "writer"
    assert first.seed_messages == ()
    assert first.is_coordinator_handoff is False
    assert first.turn_detail == {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "interaction_id": "interaction-exec",
        "turn_index": 0,
        "team_id": "pipeline-team",
        "role": "writer",
        "topology": "pipeline",
    }

    runtime.record_member_message(scheduled_turn=first, content="draft")
    second = runtime.next_turn()

    assert second is not None
    assert second.member.id == "reviewer"
    assert second.turn_detail["turn_index"] == 1
    assert len(second.seed_messages) == 1
    seed = second.seed_messages[0]
    assert seed.role is MessageRole.ASSISTANT
    assert seed.name == "writer"
    assert seed.content == "draft"


def test_workspace_id_projects_into_interaction_and_turn_detail() -> None:
    team = TeamSpec(
        id="workspace-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol={"topology": "pipeline"},
        workspace=SharedWorkspace(
            id="draft-room",
            scope="team",
            metadata={"purpose": "draft review"},
        ),
    )
    runtime = NativeTeamInteractionRuntime(team=team, interaction_id="interaction-exec")

    first = runtime.next_turn()

    assert runtime.workspace_id == "draft-room"
    assert first is not None
    assert first.workspace_id == "draft-room"
    assert first.turn_detail["workspace_id"] == "draft-room"
    assert first.turn_detail == {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "interaction_id": "interaction-exec",
        "turn_index": 0,
        "team_id": "workspace-team",
        "role": "writer",
        "topology": "pipeline",
        "workspace_id": "draft-room",
    }


def _coordinator_team() -> TeamSpec:
    return TeamSpec(
        id="coordinator-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
            AgentSpec(id="lead", role="lead"),
        ),
        protocol={
            "topology": "coordinator",
            "aggregation": "coordinator_summary",
            "coordinator_id": "lead",
        },
    )


def test_coordinator_runtime_follows_recorded_decisions_not_member_order() -> None:
    # PLAN-20260809-001 WP2a: the coordinator acts FIRST, its recorded assign
    # admits exactly its target, the return goes back to the coordinator, and
    # conclude ends the loop. The declared member order (writer, reviewer, lead)
    # plays no part: the coordinator picks reviewer before writer here.
    runtime = NativeTeamInteractionRuntime(team=_coordinator_team(), interaction_id="interaction-exec")

    lead = runtime.next_turn()
    assert lead is not None
    assert lead.member.id == "lead"
    assert lead.is_coordinator_handoff is True and lead.is_coordinator_turn is True
    assert lead.seed_messages == ()
    assert lead.turn_detail == {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "interaction_id": "interaction-exec",
        "turn_index": 0,
        "team_id": "coordinator-team",
        "role": "lead",
        "topology": "coordinator",
    }
    runtime.record_member_message(scheduled_turn=lead, content=assignment("reviewer"))
    assert runtime.decisions == (
        RecordedDecision(producer_turn_index=0, kind="assign", target_agent_id="reviewer"),
    )

    reviewer = runtime.next_turn()
    assert reviewer is not None
    assert reviewer.member.id == "reviewer"
    assert reviewer.is_coordinator_handoff is False
    assert reviewer.turn_detail["turn_index"] == 1
    # WP2b: a worker reads exactly the coordinator message carrying the assign
    # that admitted it (plus any context_refs originals; none here).
    assert [(message.name, message.content) for message in reviewer.seed_messages] == [
        ("lead", assignment("reviewer")),
    ]
    runtime.record_member_message(scheduled_turn=reviewer, content="review")

    # The consumed assign returns control to the coordinator, which reads the
    # committed return (and its own prior message).
    lead_again = runtime.next_turn()
    assert lead_again is not None
    assert lead_again.member.id == "lead" and lead_again.is_coordinator_handoff is True
    assert lead_again.turn_detail["turn_index"] == 2
    assert [(message.name, message.content) for message in lead_again.seed_messages] == [
        ("lead", assignment("reviewer")),
        ("reviewer", "review"),
    ]
    runtime.record_member_message(scheduled_turn=lead_again, content=assignment("writer"))

    writer = runtime.next_turn()
    assert writer is not None and writer.member.id == "writer"
    assert writer.turn_detail["turn_index"] == 3
    # The unreferenced peer return (reviewer's "review") is NOT relayed.
    assert [(message.name, message.content) for message in writer.seed_messages] == [
        ("lead", assignment("writer")),
    ]
    runtime.record_member_message(scheduled_turn=writer, content="draft")

    lead_last = runtime.next_turn()
    assert lead_last is not None and lead_last.member.id == "lead"
    assert [message.name for message in lead_last.seed_messages] == [
        "lead", "reviewer", "lead", "writer",
    ]
    runtime.record_member_message(scheduled_turn=lead_last, content=conclude("done"))
    assert runtime.decisions[-1] == RecordedDecision(
        producer_turn_index=4, kind="conclude", target_agent_id=None
    )
    assert runtime.next_turn() is None


def test_coordinator_runtime_fails_closed_without_a_decision() -> None:
    runtime = NativeTeamInteractionRuntime(team=_coordinator_team(), interaction_id="interaction-exec")
    lead = runtime.next_turn()
    assert lead is not None and lead.member.id == "lead"
    with pytest.raises(RuntimeError, match="no admissible decision"):
        runtime.record_member_message(scheduled_turn=lead, content="please someone do it")
    # Nothing was recorded: the coordinator is still the only next actor.
    assert runtime.decisions == ()
    again = runtime.next_turn()
    assert again is not None and again.member.id == "lead"


def test_worker_seed_relays_context_refs_verbatim_in_listed_order() -> None:
    # PLAN-20260809-001 WP2b: a peer's output reaches a worker ONLY when the
    # coordinator relays it by reference; refs resolve against Control's durable
    # message ids and are relayed verbatim, in the order the assign lists them.
    runtime = NativeTeamInteractionRuntime(team=_coordinator_team(), interaction_id="interaction-exec")
    lead = runtime.next_turn()
    assert lead is not None
    runtime.record_member_message(scheduled_turn=lead, content=assignment("reviewer"))
    reviewer = runtime.next_turn()
    assert reviewer is not None
    runtime.record_member_message(scheduled_turn=reviewer, content="review: needs a title")
    review_id = durable_message_id("interaction-exec", 1, "reviewer")
    first_assign_id = durable_message_id("interaction-exec", 0, "lead")
    lead_again = runtime.next_turn()
    assert lead_again is not None
    relay = json.dumps(
        {
            "assignment": {
                "target": "writer",
                "instruction": "add the title",
                "context_refs": [review_id, first_assign_id],
            }
        },
        sort_keys=True,
    )
    runtime.record_member_message(scheduled_turn=lead_again, content=relay)
    assert runtime.decisions[-1] == RecordedDecision(
        producer_turn_index=2,
        kind="assign",
        target_agent_id="writer",
        context_refs=(review_id, first_assign_id),
    )

    writer = runtime.next_turn()
    assert writer is not None and writer.member.id == "writer"
    assert [(message.name, message.content) for message in writer.seed_messages] == [
        ("lead", relay),
        ("reviewer", "review: needs a title"),
        ("lead", assignment("reviewer")),
    ]


def test_worker_message_mirrors_the_return_edge_to_its_assign() -> None:
    # The in-memory mirror of Control's ``in_reply_to``: the worker's message
    # answers the coordinator message that carried its assign; coordinator
    # messages answer nothing.
    runtime = NativeTeamInteractionRuntime(team=_coordinator_team(), interaction_id="interaction-exec")
    lead = runtime.next_turn()
    assert lead is not None
    runtime.record_member_message(scheduled_turn=lead, content=assignment("writer"))
    writer = runtime.next_turn()
    assert writer is not None
    runtime.record_member_message(scheduled_turn=writer, content="draft")
    lead_again = runtime.next_turn()
    assert lead_again is not None
    runtime.record_member_message(scheduled_turn=lead_again, content=conclude("ok"))
    messages = runtime._interaction.messages
    assert [(m.id, m.in_reply_to) for m in messages] == [
        (durable_message_id("interaction-exec", 0, "lead"), None),
        (durable_message_id("interaction-exec", 1, "writer"), durable_message_id("interaction-exec", 0, "lead")),
        (durable_message_id("interaction-exec", 2, "lead"), None),
    ]
