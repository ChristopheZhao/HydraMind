"""Tests for the executed-capability dead-surface freeze (ADR-0007 / S90)."""

from __future__ import annotations

import pytest

from hydramind.mas import (
    EXECUTED_MODE_TOPOLOGY_PAIRS,
    AgentSpec,
    AggregationStrategy,
    ArbitrationStrategy,
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    SharedWorkspace,
    TeamSpec,
    UnexecutedProtocolError,
    executed_protocol_violations,
    require_executed_team,
)


def _team(protocol: CollaborationProtocol, workspace: SharedWorkspace | None = None) -> TeamSpec:
    return TeamSpec(
        id="team",
        members=(
            AgentSpec(id="a", role="writer"),
            AgentSpec(id="b", role="reviewer"),
        ),
        protocol=protocol,
        workspace=workspace,
    )


def test_default_protocol_is_within_executed_envelope() -> None:
    assert executed_protocol_violations(CollaborationProtocol()) == ()


def test_coordinator_arbitration_and_none_are_executed() -> None:
    assert (
        executed_protocol_violations(
            CollaborationProtocol(
                arbitration=ArbitrationStrategy.COORDINATOR, coordinator_id="a"
            )
        )
        == ()
    )
    assert (
        executed_protocol_violations(
            CollaborationProtocol(arbitration=ArbitrationStrategy.NONE)
        )
        == ()
    )


@pytest.mark.parametrize(
    "protocol",
    [
        # Every executed CollaborationMode, topology, aggregation and arbitration
        # value is within the envelope; DEBATE (PLAN-20260809-001 WP1 group D) and
        # DELEGATION (WP2b, D1-a) are the modes deliberately outside it.
        CollaborationProtocol(
            mode=CollaborationMode.VOTE,
            aggregation=AggregationStrategy.VOTE,
            arbitration=ArbitrationStrategy.MAJORITY,
        ),
        CollaborationProtocol(
            mode=CollaborationMode.TEAM,
            topology=CollaborationTopology.COORDINATOR,
            coordinator_id="a",
        ),
        CollaborationProtocol(arbitration=ArbitrationStrategy.MAJORITY),
    ],
)
def test_all_executed_per_axis_values_pass(protocol: CollaborationProtocol) -> None:
    assert executed_protocol_violations(protocol) == ()


def test_executed_envelope_equals_full_enums_except_debate_and_delegation() -> None:
    from hydramind.mas.capability import (
        EXECUTED_AGGREGATIONS,
        EXECUTED_ARBITRATIONS,
        EXECUTED_MODES,
        EXECUTED_TOPOLOGIES,
    )

    # DEBATE is declared in the ontology but NOT executed: the runtime has no
    # debate scheduler and Control binds no typed outcome to a multi-round
    # debate (PLAN-20260809-001 WP1 group D). Its design is deferred
    # (DP-20260815-001); it is not silently degraded to TEAM/BROADCAST.
    # DELEGATION is declared but NOT executed either: it named the same
    # centralized hub-and-spoke recipe as TEAM/COORDINATOR (WP2b, D1-a).
    assert EXECUTED_MODES == frozenset(CollaborationMode) - {
        CollaborationMode.DEBATE,
        CollaborationMode.DELEGATION,
    }
    assert CollaborationMode.DEBATE not in EXECUTED_MODES
    assert CollaborationMode.DELEGATION not in EXECUTED_MODES
    assert EXECUTED_TOPOLOGIES == frozenset(CollaborationTopology)
    assert EXECUTED_AGGREGATIONS == frozenset(AggregationStrategy)
    assert EXECUTED_ARBITRATIONS == frozenset(ArbitrationStrategy)


def test_executed_mode_topology_matrix_names_supported_pairs() -> None:
    assert EXECUTED_MODE_TOPOLOGY_PAIRS == frozenset(
        {
            (CollaborationMode.TEAM, CollaborationTopology.BROADCAST),
            (CollaborationMode.TEAM, CollaborationTopology.PIPELINE),
            (CollaborationMode.TEAM, CollaborationTopology.COORDINATOR),
            (CollaborationMode.VOTE, CollaborationTopology.BROADCAST),
        }
    )
    assert all(mode is not CollaborationMode.DEBATE for mode, _ in EXECUTED_MODE_TOPOLOGY_PAIRS)
    assert all(
        mode is not CollaborationMode.DELEGATION for mode, _ in EXECUTED_MODE_TOPOLOGY_PAIRS
    )


@pytest.mark.parametrize(
    "protocol",
    [
        CollaborationProtocol(
            mode=CollaborationMode.DEBATE,
            topology=CollaborationTopology.BROADCAST,
        ),
        CollaborationProtocol(
            mode=CollaborationMode.DEBATE,
            topology=CollaborationTopology.PIPELINE,
        ),
        CollaborationProtocol(
            mode=CollaborationMode.DEBATE,
            topology=CollaborationTopology.COORDINATOR,
            coordinator_id="a",
        ),
    ],
)
def test_debate_is_rejected_on_every_topology(protocol: CollaborationProtocol) -> None:
    # The mode itself is unexecuted, so the violation names the MODE (and the
    # pair clause does not fire: there is no executed pairing to compare against).
    assert executed_protocol_violations(protocol) == ("mode='debate' is not executed",)
    with pytest.raises(UnexecutedProtocolError, match="mode='debate' is not executed"):
        require_executed_team(_team(protocol))


@pytest.mark.parametrize(
    "protocol",
    [
        CollaborationProtocol(
            mode=CollaborationMode.DELEGATION,
            topology=CollaborationTopology.COORDINATOR,
            coordinator_id="a",
        ),
        CollaborationProtocol(mode=CollaborationMode.DELEGATION),
    ],
)
def test_delegation_is_rejected_as_an_unexecuted_mode(protocol: CollaborationProtocol) -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION left the executed envelope. The
    # violation names the MODE, on the coordinator topology it used to alias and
    # on any other; the enum value stays so the declaration can be named.
    assert executed_protocol_violations(protocol) == ("mode='delegation' is not executed",)
    with pytest.raises(UnexecutedProtocolError, match="mode='delegation' is not executed"):
        require_executed_team(_team(protocol))


@pytest.mark.parametrize(
    "protocol",
    [
        # Every pairing a VALIDATED protocol can express is executed (VOTE forces
        # BROADCAST), so the pair clause is proven on unvalidated instances: the
        # pure predicate must still reject them.
        CollaborationProtocol.model_construct(
            mode=CollaborationMode.VOTE,
            topology=CollaborationTopology.PIPELINE,
            aggregation=AggregationStrategy.VOTE,
            arbitration=ArbitrationStrategy.MAJORITY,
            coordinator_id=None,
            vote_options=("yes", "no"),
            metadata={},
        ),
        CollaborationProtocol.model_construct(
            mode=CollaborationMode.VOTE,
            topology=CollaborationTopology.COORDINATOR,
            aggregation=AggregationStrategy.VOTE,
            arbitration=ArbitrationStrategy.MAJORITY,
            coordinator_id="a",
            vote_options=("yes", "no"),
            metadata={},
        ),
    ],
)
def test_executed_protocol_violations_rejects_unsupported_mode_topology_pairs(
    protocol: CollaborationProtocol,
) -> None:
    assert executed_protocol_violations(protocol) == (
        "mode/topology pair "
        f"{protocol.mode.value!r}/{protocol.topology.value!r} is not executed",
    )
    team = TeamSpec.model_construct(
        id="team",
        members=(AgentSpec(id="a", role="writer"), AgentSpec(id="b", role="reviewer")),
        protocol=protocol,
        workspace=None,
        tools=(),
        metadata={},
    )
    with pytest.raises(UnexecutedProtocolError, match="mode/topology pair"):
        require_executed_team(team)


def test_pipeline_topology_is_executed() -> None:
    # S94 widened the executed envelope by exactly one topology (lock-step with
    # PipelineStrategy); a TEAM/PIPELINE team is now within the envelope.
    assert executed_protocol_violations(
        CollaborationProtocol(topology=CollaborationTopology.PIPELINE)
    ) == ()
    require_executed_team(
        _team(CollaborationProtocol(topology=CollaborationTopology.PIPELINE))
    )


def test_coordinator_topology_and_summary_aggregation_are_executed() -> None:
    # S95 widened the envelope lock-step with CoordinatorStrategy: COORDINATOR
    # topology + COORDINATOR_SUMMARY aggregation are now executed.
    assert executed_protocol_violations(
        CollaborationProtocol(
            topology=CollaborationTopology.COORDINATOR,
            aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
            coordinator_id="a",
        )
    ) == ()
    require_executed_team(
        _team(
            CollaborationProtocol(
                topology=CollaborationTopology.COORDINATOR,
                aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
                coordinator_id="a",
            )
        )
    )


def test_workspace_is_a_scope_marker_with_no_executable_refs() -> None:
    # S102 (execute-or-remove): SharedWorkspace.artifact_refs/memory_refs were
    # REMOVED (collaboration flows through the message-passing kernel seam, not
    # workspace references), so a workspace no longer affects the executed envelope.
    assert not hasattr(SharedWorkspace(id="w"), "artifact_refs")
    assert not hasattr(SharedWorkspace(id="w"), "memory_refs")
    require_executed_team(_team(CollaborationProtocol(), workspace=SharedWorkspace(id="w")))


def test_require_executed_team_passes_for_executed_team() -> None:
    require_executed_team(_team(CollaborationProtocol(coordinator_id="a")))


def test_require_executed_team_fails_closed_for_debate() -> None:
    # PLAN-20260809-001 WP1 group D reversed S100 for DEBATE: the mode is still
    # declared in the ontology (the enum value stays) but fails closed everywhere
    # ``require_executed_team`` guards — projection, workflow admission, executor.
    with pytest.raises(UnexecutedProtocolError, match="mode='debate' is not executed"):
        require_executed_team(_team(CollaborationProtocol(mode=CollaborationMode.DEBATE)))
