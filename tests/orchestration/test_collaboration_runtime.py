"""Native team interaction runtime boundary tests."""

from __future__ import annotations

import json

import pytest

from hydramind.control.interaction_state import durable_message_id
from hydramind.harness import MessageRole
from hydramind.mas import ORCHESTRATOR_ACTOR_ID, AgentSpec, SharedWorkspace, TeamSpec
from hydramind.mas.coordination_decision import (
    coordination_decision_digest,
    parse_coordination_decision,
)
from hydramind.mas.protocol_semantics import DecisionFact, reply_target
from hydramind.observability.event_details import EVENT_DETAIL_SCHEMA_VERSION
from hydramind.orchestration.builtin_prompts.orchestrator import (
    MESSAGE_ID_HEADER_TEMPLATE,
    render_orchestrator_instructions,
)
from hydramind.orchestration.collaboration_runtime import NativeTeamInteractionRuntime
from tests.orchestration.plan001_wp0r_support import assignment, conclude

HUB = ORCHESTRATOR_ACTOR_ID


def _hub_view(turn_index: int, sender: str, content: str) -> str:
    """How the orchestrator reads a committed message (WP4d, R8): Control's id, then the content."""

    message_id = durable_message_id("interaction-exec", turn_index, sender)
    return f"{MESSAGE_ID_HEADER_TEMPLATE.format(message_id=message_id)}\n{content}"


def _fact(turn_index: int, producer: str, content: str) -> DecisionFact:
    """The decision fact the runtime mirrors for a committed orchestrator message."""

    decision = parse_coordination_decision(content)
    assert decision is not None
    return DecisionFact(
        producer_turn_index=turn_index,
        producer_agent_id=producer,
        kind=decision.kind,
        target=getattr(decision, "target", None),
        context_refs=getattr(decision, "context_refs", ()),
        digest=coordination_decision_digest(decision),
    )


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
    assert first.actor.id == "writer"
    assert first.seed_messages == ()
    assert first.is_orchestrator_turn is False
    assert first.turn_detail == {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "interaction_id": "interaction-exec",
        "turn_index": 0,
        "team_id": "pipeline-team",
        "role": "writer",
        "topology": "pipeline",
    }

    runtime.record_message(scheduled_turn=first, content="draft")
    second = runtime.next_turn()

    assert second is not None
    assert second.actor.id == "reviewer"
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


def _autonomous_team() -> TeamSpec:
    return TeamSpec(
        id="autonomous-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol={
            "orchestration": "autonomous",
            "topology": "broadcast",
            "aggregation": "coordinator_summary",
        },
    )


def _autonomous_runtime() -> NativeTeamInteractionRuntime:
    # ADR-0013: the hub is the orchestrator's own turn under the node's role
    # ("lead" here), never a roster member.
    return NativeTeamInteractionRuntime(
        team=_autonomous_team(),
        interaction_id="interaction-exec",
        orchestrator=AgentSpec(id=HUB, role="lead"),
    )


def test_autonomous_runtime_requires_the_orchestrator_spec() -> None:
    with pytest.raises(ValueError, match="requires the orchestrator's AgentSpec"):
        NativeTeamInteractionRuntime(team=_autonomous_team(), interaction_id="interaction-exec")
    with pytest.raises(ValueError, match="reserved id"):
        NativeTeamInteractionRuntime(
            team=_autonomous_team(),
            interaction_id="interaction-exec",
            orchestrator=AgentSpec(id="lead", role="lead"),
        )


def test_autonomous_runtime_follows_recorded_decisions_not_member_order() -> None:
    # PLAN-20260809-001 WP2a/WP4b: the orchestrator acts FIRST, its recorded
    # assign admits exactly its target, the return goes back to the
    # orchestrator, and conclude ends the loop. The declared roster order
    # (writer, reviewer) plays no part: the orchestrator picks reviewer first.
    runtime = _autonomous_runtime()

    lead = runtime.next_turn()
    assert lead is not None
    assert lead.actor.id == HUB
    assert lead.is_orchestrator_turn is True
    assert lead.seed_messages == ()
    assert lead.turn_detail == {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "interaction_id": "interaction-exec",
        "turn_index": 0,
        "team_id": "autonomous-team",
        "role": "lead",
        "topology": "broadcast",
    }
    runtime.record_message(scheduled_turn=lead, content=assignment("reviewer"))
    assert runtime.decisions == (_fact(0, HUB, assignment("reviewer")),)

    reviewer = runtime.next_turn()
    assert reviewer is not None
    assert reviewer.actor.id == "reviewer"
    assert reviewer.is_orchestrator_turn is False
    assert reviewer.turn_detail["turn_index"] == 1
    # WP2b: a sub-agent reads exactly the orchestrator message carrying the
    # assign that admitted it (plus any context_refs originals; none here).
    assert [(message.name, message.content) for message in reviewer.seed_messages] == [
        (HUB, assignment("reviewer")),
    ]
    runtime.record_message(scheduled_turn=reviewer, content="review")

    # The consumed assign returns control to the orchestrator, which reads the
    # committed return (and its own prior message).
    lead_again = runtime.next_turn()
    assert lead_again is not None
    assert lead_again.actor.id == HUB and lead_again.is_orchestrator_turn is True
    assert lead_again.turn_detail["turn_index"] == 2
    assert [(message.name, message.content) for message in lead_again.seed_messages] == [
        (HUB, _hub_view(0, HUB, assignment("reviewer"))),
        ("reviewer", _hub_view(1, "reviewer", "review")),
    ]
    runtime.record_message(scheduled_turn=lead_again, content=assignment("writer"))

    writer = runtime.next_turn()
    assert writer is not None and writer.actor.id == "writer"
    assert writer.turn_detail["turn_index"] == 3
    # The unreferenced peer return (reviewer's "review") is NOT relayed.
    assert [(message.name, message.content) for message in writer.seed_messages] == [
        (HUB, assignment("writer")),
    ]
    runtime.record_message(scheduled_turn=writer, content="draft")

    lead_last = runtime.next_turn()
    assert lead_last is not None and lead_last.actor.id == HUB
    assert [message.name for message in lead_last.seed_messages] == [
        HUB, "reviewer", HUB, "writer",
    ]
    assert [message.content.split("\n", 1)[0] for message in lead_last.seed_messages] == [
        MESSAGE_ID_HEADER_TEMPLATE.format(
            message_id=durable_message_id("interaction-exec", index, sender)
        )
        for index, sender in enumerate((HUB, "reviewer", HUB, "writer"))
    ]
    runtime.record_message(scheduled_turn=lead_last, content=conclude("done"))
    assert runtime.decisions[-1] == _fact(4, HUB, conclude("done"))
    assert runtime.next_turn() is None


def test_autonomous_runtime_fails_closed_without_a_decision() -> None:
    runtime = _autonomous_runtime()
    lead = runtime.next_turn()
    assert lead is not None and lead.actor.id == HUB
    with pytest.raises(RuntimeError, match="no admissible decision"):
        runtime.record_message(scheduled_turn=lead, content="please someone do it")
    # Nothing was recorded: the orchestrator is still the only next actor.
    assert runtime.decisions == ()
    again = runtime.next_turn()
    assert again is not None and again.actor.id == HUB


def test_orchestrator_seed_shows_control_message_ids_and_the_prompt_names_them() -> None:
    # PLAN-20260809-001 WP4d (R8): the hub can relay only what it can name. Its
    # seed renders every committed message under Control's durable id (a header
    # line the coordination prompt tells it to copy into ``context_refs``);
    # sub-agents read the bare content.
    runtime = _autonomous_runtime()
    team = _autonomous_team()
    lead = runtime.next_turn()
    assert lead is not None
    runtime.record_message(scheduled_turn=lead, content=assignment("writer"))
    writer = runtime.next_turn()
    assert writer is not None
    assert [message.content for message in writer.seed_messages] == [assignment("writer")]
    runtime.record_message(scheduled_turn=writer, content="draft v1")
    writer_id = durable_message_id("interaction-exec", 1, "writer")

    lead_again = runtime.next_turn()
    assert lead_again is not None
    assert [(message.name, message.content) for message in lead_again.seed_messages] == [
        (HUB, _hub_view(0, HUB, assignment("writer"))),
        ("writer", f"[message id: {writer_id}]\ndraft v1"),
    ]
    instructions = render_orchestrator_instructions("node task", team)
    assert instructions.startswith("node task\n\n")
    assert MESSAGE_ID_HEADER_TEMPLATE.format(message_id="<id>") in instructions
    assert "context_refs may name only ids shown in those headers" in instructions

    # The id the header shows is the id Control resolves: relaying it works.
    relay = json.dumps(
        {"assignment": {"target": "reviewer", "instruction": "check", "context_refs": [writer_id]}},
        sort_keys=True,
    )
    runtime.record_message(scheduled_turn=lead_again, content=relay)
    reviewer = runtime.next_turn()
    assert reviewer is not None and reviewer.actor.id == "reviewer"
    assert [(message.name, message.content) for message in reviewer.seed_messages] == [
        (HUB, relay),
        ("writer", "draft v1"),
    ]


def test_worker_seed_relays_context_refs_verbatim_in_listed_order() -> None:
    # PLAN-20260809-001 WP2b: a peer's output reaches a sub-agent ONLY when the
    # orchestrator relays it by reference; refs resolve against Control's
    # durable message ids and are relayed verbatim, in the listed order.
    runtime = _autonomous_runtime()
    lead = runtime.next_turn()
    assert lead is not None
    runtime.record_message(scheduled_turn=lead, content=assignment("reviewer"))
    reviewer = runtime.next_turn()
    assert reviewer is not None
    runtime.record_message(scheduled_turn=reviewer, content="review: needs a title")
    review_id = durable_message_id("interaction-exec", 1, "reviewer")
    first_assign_id = durable_message_id("interaction-exec", 0, HUB)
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
    runtime.record_message(scheduled_turn=lead_again, content=relay)
    # WP4a: the refs ride on the recorded fact itself; nothing re-parses content.
    assert runtime.decisions[-1] == _fact(2, HUB, relay)
    assert runtime.decisions[-1].context_refs == (review_id, first_assign_id)

    writer = runtime.next_turn()
    assert writer is not None and writer.actor.id == "writer"
    assert [(message.name, message.content) for message in writer.seed_messages] == [
        (HUB, relay),
        ("reviewer", "review: needs a title"),
        (HUB, assignment("reviewer")),
    ]


def test_worker_message_mirrors_the_return_edge_to_its_assign() -> None:
    # The return edge is not a stored field of the runtime's mirror: it is
    # derived from the same facts by the same ``reply_target`` Control uses for
    # ``in_reply_to`` (WP4a). The sub-agent's message answers the orchestrator
    # message that carried its assign; orchestrator messages answer nothing.
    runtime = _autonomous_runtime()
    team = _autonomous_team()
    lead = runtime.next_turn()
    assert lead is not None
    runtime.record_message(scheduled_turn=lead, content=assignment("writer"))
    writer = runtime.next_turn()
    assert writer is not None
    runtime.record_message(scheduled_turn=writer, content="draft")
    lead_again = runtime.next_turn()
    assert lead_again is not None
    runtime.record_message(scheduled_turn=lead_again, content=conclude("ok"))
    edges = [
        (message.id, reply_target(team.protocol, runtime.facts, message.turn_index, message.sender))
        for message in runtime.facts.messages
    ]
    assert edges == [
        (durable_message_id("interaction-exec", 0, HUB), None),
        (durable_message_id("interaction-exec", 1, "writer"), durable_message_id("interaction-exec", 0, HUB)),
        (durable_message_id("interaction-exec", 2, HUB), None),
    ]
