"""Native MAS contract validation."""

from __future__ import annotations

import pytest

from hydramind.mas import (
    ORCHESTRATOR_ACTOR_ID,
    AgentSpec,
    AggregationStrategy,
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
        protocol=CollaborationProtocol(mode=CollaborationMode.TEAM),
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
    assert payload["protocol"]["orchestration"] == "declared"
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


def test_team_rejects_the_reserved_orchestrator_id() -> None:
    # ADR-0013: the hub is the session orchestrator, never a roster member.
    with pytest.raises(ValueError, match="reserved for the session orchestrator"):
        TeamSpec(
            id="bad-roster",
            members=(
                AgentSpec(id="writer", role="writer"),
                AgentSpec(id=ORCHESTRATOR_ACTOR_ID, role="lead"),
            ),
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


def test_debate_carries_no_rounds_semantics() -> None:
    # PLAN-20260809-001 WP1 group D: the DEBATE enum value remains declared so a
    # planner/user can name it and be rejected by the capability guard, but the
    # contract layer no longer interprets metadata.rounds (no debate behavior).
    import hydramind.mas.contracts as contracts_module

    assert not hasattr(contracts_module, "debate_rounds")
    assert not hasattr(contracts_module, "DEFAULT_DEBATE_ROUNDS")
    protocol = CollaborationProtocol(mode=CollaborationMode.DEBATE, metadata={"rounds": "1"})
    assert protocol.metadata == {"rounds": "1"}


def test_coordinator_summary_requires_autonomous_orchestration() -> None:
    # ADR-0013: the orchestration mode is stated, never inferred from the aggregation.
    with pytest.raises(
        ValueError,
        match="coordinator_summary aggregation requires orchestration=autonomous",
    ):
        CollaborationProtocol(aggregation=AggregationStrategy.COORDINATOR_SUMMARY)

    autonomous = CollaborationProtocol(
        orchestration="autonomous", aggregation=AggregationStrategy.COORDINATOR_SUMMARY
    )
    assert autonomous.topology is CollaborationTopology.BROADCAST


def test_autonomous_orchestration_requires_team_broadcast_and_summary() -> None:
    with pytest.raises(ValueError, match="autonomous orchestration requires mode=team"):
        CollaborationProtocol(
            orchestration="autonomous",
            mode=CollaborationMode.DEBATE,
            aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
        )
    with pytest.raises(ValueError, match="autonomous orchestration requires topology=broadcast"):
        CollaborationProtocol(
            orchestration="autonomous",
            topology=CollaborationTopology.PIPELINE,
            aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
        )
    with pytest.raises(
        ValueError, match="autonomous orchestration requires aggregation=coordinator_summary"
    ):
        CollaborationProtocol(orchestration="autonomous")
    with pytest.raises(ValueError, match="Input should be 'declared' or 'autonomous'"):
        CollaborationProtocol(orchestration="coordinator")  # type: ignore[arg-type]


def test_delegation_stays_declared_but_carries_no_protocol_rule() -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION is no longer executed, so the
    # contract keeps only the enum value (it can be named and rejected by
    # ``hydramind.mas.capability``); it carries no orchestration rule of its
    # own — autonomous orchestration is ``mode=team`` only (WP4b, ADR-0013).
    assert CollaborationMode("delegation") is CollaborationMode.DELEGATION
    protocol = CollaborationProtocol(mode=CollaborationMode.DELEGATION)
    assert protocol.topology is CollaborationTopology.BROADCAST
    with pytest.raises(ValueError, match="autonomous orchestration requires mode=team"):
        CollaborationProtocol(
            mode=CollaborationMode.DELEGATION,
            orchestration="autonomous",
            aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
        )
