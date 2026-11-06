"""Native team member runtime boundary tests."""

from __future__ import annotations

import pytest

from hydramind.harness import Message, MessageRole, ToolSpec
from hydramind.mas import ORCHESTRATOR_ACTOR_ID, AgentSpec, SharedWorkspace, TeamSpec
from hydramind.orchestration.collaboration import CollaborationExecutionRequest
from hydramind.orchestration.collaboration_member import (
    member_parent_metadata,
    member_seed_messages,
    tools_for_agent,
)


def test_tools_for_agent_filters_declared_member_subset_in_order() -> None:
    tools = [
        ToolSpec(name="search.web", description="search"),
        ToolSpec(name="artifact.write_text", description="write"),
        ToolSpec(name="artifact.read_text", description="read"),
    ]
    agent = AgentSpec(
        id="writer",
        role="writer",
        tools=("artifact.read_text", "search.web"),
    )

    filtered = tools_for_agent(tools, agent)

    assert filtered is not None
    assert [tool.name for tool in filtered] == ["artifact.read_text", "search.web"]


def test_tools_for_agent_fails_closed_when_member_tool_is_unavailable() -> None:
    tools = [ToolSpec(name="search.web", description="search")]
    agent = AgentSpec(
        id="writer",
        role="writer",
        tools=("artifact.write_text",),
    )

    with pytest.raises(
        RuntimeError,
        match=r"agent 'writer' declares unavailable tool\(s\): "
        r"\['artifact\.write_text'\]",
    ):
        tools_for_agent(tools, agent)


def test_tools_for_agent_requires_provider_when_member_declares_tools() -> None:
    agent = AgentSpec(id="writer", role="writer", tools=("search.web",))

    with pytest.raises(
        RuntimeError,
        match="agent 'writer' declares tools but node has no tool provider",
    ):
        tools_for_agent(None, agent)


def test_member_parent_metadata_preserves_team_context_shape() -> None:
    team = TeamSpec(
        id="team",
        members=(AgentSpec(id="writer", role="writer"),),
        workspace=SharedWorkspace(id="shared"),
    )
    request = CollaborationExecutionRequest(
        session_id="sess",
        node_key="write",
        execution_id="exec",
        assignment_id='assignment-fixture',
        trace_id="trace",
        messages=[Message(role=MessageRole.USER, content="work")],
        system="system",
        tools=None,
        agent_role="coordinator",
        node_config={"mas_team": team.model_dump(mode="json")},
        harness_id="HydraMindExecutionHarness",
        child_harness=None,
    )

    assert member_parent_metadata(
        team=team,
        member=team.members[0],
        request=request,
    ) == {
        "session_id": "sess",
        "node_key": "write",
        "execution_mode": "team",
        "team_id": "team",
        "member_id": "writer",
        "workspace_id": "shared",
    }


def test_autonomous_sub_agent_seed_is_the_relay_alone_and_the_hub_keeps_the_node_task() -> None:
    # PLAN-20260809-001 WP4d (R5): seed composition per (orchestration, actor).
    # An autonomous sub-agent starts from exactly the runtime's relay; the
    # orchestrator and every declared-recipe member also read the node task.
    task = [Message(role=MessageRole.USER, content="node task + upstream outputs + memory")]
    relay = (
        Message(role=MessageRole.ASSISTANT, content="assign writer", name=ORCHESTRATOR_ACTOR_ID),
    )
    writer = AgentSpec(id="writer", role="writer")
    reviewer = AgentSpec(id="reviewer", role="reviewer")
    hub = AgentSpec(id=ORCHESTRATOR_ACTOR_ID, role="lead")
    request = CollaborationExecutionRequest(
        session_id="session",
        node_key="node",
        execution_id="exec",
        assignment_id='assignment-fixture',
        trace_id="trace",
        messages=task,
        system="node system",
        tools=None,
        agent_role="lead",
        node_config={},
        harness_id="harness",
        child_harness=None,
    )
    autonomous = TeamSpec(
        id="autonomous",
        members=(writer, reviewer),
        protocol={
            "orchestration": "autonomous",
            "topology": "broadcast",
            "aggregation": "coordinator_summary",
        },
    )

    assert member_seed_messages(
        team=autonomous, member=writer, request=request, seed_messages=relay
    ) == relay
    assert member_seed_messages(
        team=autonomous, member=hub, request=request, seed_messages=relay
    ) == (*relay, *task)
    for topology in ("broadcast", "pipeline"):
        declared = TeamSpec(id="declared", members=(writer, reviewer), protocol={"topology": topology})
        assert member_seed_messages(
            team=declared, member=reviewer, request=request, seed_messages=relay
        ) == (*relay, *task)
