"""Native MAS contract validation."""

from __future__ import annotations

import pytest

from hydramind.mas import (
    AgentSpec,
    AggregationStrategy,
    ArbitrationStrategy,
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    SharedWorkspace,
    TeamSpec,
    WorkspaceScope,
)


def test_public_native_mas_contracts_round_trip_json() -> None:
    team = TeamSpec(
        id="analysis-team",
        tools=("artifact.write_text",),
        members=(
            AgentSpec(
                id="researcher",
                role="researcher",
                description="Find facts",
                tools=("artifact.write_text",),
            ),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol=CollaborationProtocol(
            mode=CollaborationMode.TEAM,
            coordinator_id="reviewer",
        ),
        workspace=SharedWorkspace(
            id="ws-analysis",
            scope=WorkspaceScope.TEAM,
            metadata={"purpose": "draft review"},
        ),
    )

    payload = team.model_dump(mode="json")
    restored = TeamSpec.model_validate(payload)

    assert restored == team
    assert payload["protocol"]["mode"] == "team"
    assert restored.declared_tools() == ("artifact.write_text",)


@pytest.mark.parametrize("field_name", ["artifact_refs", "memory_refs"])
def test_shared_workspace_rejects_removed_reference_fields(field_name: str) -> None:
    with pytest.raises(ValueError, match="Extra inputs"):
        SharedWorkspace(id="ws", **{field_name: ("removed",)})


def test_team_rejects_duplicate_member_ids() -> None:
    with pytest.raises(ValueError, match="duplicate team member"):
        TeamSpec(
            id="dup-team",
            members=(
                AgentSpec(id="same", role="researcher"),
                AgentSpec(id="same", role="reviewer"),
            ),
        )


def test_team_rejects_unknown_coordinator_id() -> None:
    with pytest.raises(ValueError, match="is not a team member"):
        TeamSpec(
            id="bad-coordinator",
            members=(AgentSpec(id="writer", role="writer"),),
            protocol=CollaborationProtocol(coordinator_id="reviewer"),
        )


def test_team_member_tools_must_fit_team_tool_contract() -> None:
    with pytest.raises(ValueError, match="outside team tools"):
        TeamSpec(
            id="tool-team",
            tools=("search.web",),
            members=(
                AgentSpec(
                    id="image",
                    role="designer",
                    tools=("image.generate",),
                ),
            ),
        )


def test_vote_mode_requires_vote_aggregation_and_broadcast_topology() -> None:
    with pytest.raises(ValueError, match="vote mode requires aggregation=vote"):
        CollaborationProtocol(mode=CollaborationMode.VOTE)

    with pytest.raises(ValueError, match="vote mode requires topology=broadcast"):
        CollaborationProtocol(
            mode=CollaborationMode.VOTE,
            topology=CollaborationTopology.COORDINATOR,
            aggregation=AggregationStrategy.VOTE,
            arbitration=ArbitrationStrategy.MAJORITY,
            coordinator_id="lead",
        )


def test_vote_mode_requires_majority_arbitration() -> None:
    with pytest.raises(ValueError, match="vote mode requires arbitration=majority"):
        CollaborationProtocol(
            mode=CollaborationMode.VOTE,
            aggregation=AggregationStrategy.VOTE,
        )

    with pytest.raises(ValueError, match="vote mode requires arbitration=majority"):
        CollaborationProtocol(
            mode=CollaborationMode.VOTE,
            aggregation=AggregationStrategy.VOTE,
            arbitration=ArbitrationStrategy.NONE,
        )

    assert CollaborationProtocol(
        mode=CollaborationMode.VOTE,
        aggregation=AggregationStrategy.VOTE,
        arbitration=ArbitrationStrategy.MAJORITY,
    ).arbitration is ArbitrationStrategy.MAJORITY


def test_vote_aggregation_requires_vote_mode() -> None:
    with pytest.raises(ValueError, match="vote aggregation requires mode=vote"):
        CollaborationProtocol(aggregation=AggregationStrategy.VOTE)


def test_debate_carries_no_rounds_semantics() -> None:
    # PLAN-20260809-001 WP1 group D: the DEBATE enum value remains declared so a
    # planner/user can name it and be rejected by the capability guard, but the
    # contract layer no longer interprets metadata.rounds (no debate behavior).
    import hydramind.mas.contracts as contracts_module

    assert not hasattr(contracts_module, "debate_rounds")
    assert not hasattr(contracts_module, "DEFAULT_DEBATE_ROUNDS")
    protocol = CollaborationProtocol(mode=CollaborationMode.DEBATE, metadata={"rounds": "1"})
    assert protocol.metadata == {"rounds": "1"}


def test_coordinator_summary_requires_coordinator_topology_and_identity() -> None:
    with pytest.raises(
        ValueError,
        match="coordinator_summary aggregation requires topology=coordinator",
    ):
        CollaborationProtocol(aggregation=AggregationStrategy.COORDINATOR_SUMMARY)

    with pytest.raises(
        ValueError,
        match=r"coordinator_summary aggregation requires protocol\.coordinator_id",
    ):
        CollaborationProtocol(
            topology=CollaborationTopology.COORDINATOR,
            aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
        )


def test_coordinator_topology_requires_coordinator_identity() -> None:
    with pytest.raises(
        ValueError,
        match=r"coordinator topology requires protocol\.coordinator_id",
    ):
        CollaborationProtocol(topology=CollaborationTopology.COORDINATOR)


def test_delegation_stays_declared_but_carries_no_protocol_rule() -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION is no longer executed, so the
    # contract keeps only the enum value (it can be named and rejected by
    # ``hydramind.mas.capability``); its former topology/coordinator rules were
    # those of TEAM/COORDINATOR, which still apply through the topology clause.
    assert CollaborationMode("delegation") is CollaborationMode.DELEGATION
    protocol = CollaborationProtocol(mode=CollaborationMode.DELEGATION)
    assert protocol.topology is CollaborationTopology.BROADCAST
    with pytest.raises(
        ValueError,
        match=r"coordinator topology requires protocol\.coordinator_id",
    ):
        CollaborationProtocol(
            mode=CollaborationMode.DELEGATION,
            topology=CollaborationTopology.COORDINATOR,
        )
