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
            CollaborationProtocol(arbitration=ArbitrationStrategy.COORDINATOR)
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
        # value is within the envelope; DEBATE (PLAN-20260809-001 WP1 group D),
        # DELEGATION (WP2b, D1-a) and VOTE (WP4c) are the modes deliberately outside it.
        CollaborationProtocol(
            orchestration="autonomous",
            mode=CollaborationMode.TEAM,
            aggregation=AggregationStrategy.COORDINATOR_SUMMARY,
        ),
        CollaborationProtocol(topology=CollaborationTopology.PIPELINE),
        CollaborationProtocol(arbitration=ArbitrationStrategy.NONE),
    ],
)
def test_all_executed_per_axis_values_pass(protocol: CollaborationProtocol) -> None:
    assert executed_protocol_violations(protocol) == ()


def test_executed_envelope_equals_full_enums_except_debate_delegation_and_vote() -> None:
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
    # DELEGATION is declared but NOT executed either: it named the retired
    # member-led hub recipe under a second label (WP2b, D1-a); WP4b (ADR-0013)
    # retired that recipe itself — autonomous orchestration is an explicit
    # ``orchestration`` mode, not a topology, so the topology enum is fully executed.
    # VOTE left the envelope in WP4c (2026-09-27) together with the VOTE
    # aggregation and MAJORITY arbitration that only it used: no centralized
    # design ships voting as a mode; the enum values stay so a declaration is
    # named and rejected.
    assert EXECUTED_MODES == frozenset(CollaborationMode) - {
        CollaborationMode.DEBATE,
        CollaborationMode.DELEGATION,
        CollaborationMode.VOTE,
    }
    assert CollaborationMode.DEBATE not in EXECUTED_MODES
    assert CollaborationMode.DELEGATION not in EXECUTED_MODES
    assert CollaborationMode.VOTE not in EXECUTED_MODES
    assert EXECUTED_TOPOLOGIES == frozenset(CollaborationTopology)
    assert EXECUTED_AGGREGATIONS == frozenset(AggregationStrategy) - {AggregationStrategy.VOTE}
    assert EXECUTED_ARBITRATIONS == frozenset(ArbitrationStrategy) - {
        ArbitrationStrategy.MAJORITY
    }


def test_executed_mode_topology_matrix_names_supported_pairs() -> None:
    assert EXECUTED_MODE_TOPOLOGY_PAIRS == frozenset(
        {
            (CollaborationMode.TEAM, CollaborationTopology.BROADCAST),
            (CollaborationMode.TEAM, CollaborationTopology.PIPELINE),
        }
    )
    assert all(mode is CollaborationMode.TEAM for mode, _ in EXECUTED_MODE_TOPOLOGY_PAIRS)
    # WP4c: the executed pairs are the full product of the executed modes and
    # topologies, so the pair clause of ``executed_protocol_violations`` is a
    # dormant guard for future enum values, never a live restriction today.
    from hydramind.mas.capability import EXECUTED_MODES, EXECUTED_TOPOLOGIES

    assert EXECUTED_MODE_TOPOLOGY_PAIRS == frozenset(
        (mode, topology) for mode in EXECUTED_MODES for topology in EXECUTED_TOPOLOGIES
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
            topology=CollaborationTopology.PIPELINE,
        ),
        CollaborationProtocol(mode=CollaborationMode.DELEGATION),
    ],
)
def test_delegation_is_rejected_as_an_unexecuted_mode(protocol: CollaborationProtocol) -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION left the executed envelope. The
    # violation names the MODE on any topology; the enum value stays so the
    # declaration can be named.
    assert executed_protocol_violations(protocol) == ("mode='delegation' is not executed",)
    with pytest.raises(UnexecutedProtocolError, match="mode='delegation' is not executed"):
        require_executed_team(_team(protocol))


@pytest.mark.parametrize(
    "protocol",
    [
        pytest.param(
            CollaborationProtocol(
                mode=CollaborationMode.VOTE,
                topology=CollaborationTopology.BROADCAST,
                aggregation=AggregationStrategy.VOTE,
                arbitration=ArbitrationStrategy.MAJORITY,
            ),
            id="vote-recipe",
        ),
        pytest.param(CollaborationProtocol(mode=CollaborationMode.VOTE), id="vote-mode"),
        pytest.param(
            CollaborationProtocol(aggregation=AggregationStrategy.VOTE), id="vote-aggregation"
        ),
        pytest.param(
            CollaborationProtocol(arbitration=ArbitrationStrategy.MAJORITY),
            id="majority-arbitration",
        ),
    ],
)
def test_vote_and_majority_are_rejected_at_require_executed_team_and_admission(
    protocol: CollaborationProtocol,
) -> None:
    # PLAN-20260809-001 WP4c (2026-09-27): VOTE left the executed envelope as a
    # mode, an aggregation and (MAJORITY) an arbitration. Each declared axis is
    # named by the violation; the team fails closed at ``require_executed_team``
    # and at workflow admission, before any member could run.
    from hydramind.control import BUILTIN_NO_GATE_POLICY, WorkflowBlueprint, WorkflowNodeSpec
    from hydramind.control.workflow_contract import (
        WorkflowAdmissionError,
        validate_workflow_blueprint,
    )

    expected = []
    if protocol.mode is CollaborationMode.VOTE:
        expected.append("mode='vote' is not executed")
    if protocol.aggregation is AggregationStrategy.VOTE:
        expected.append("aggregation='vote' is not executed")
    if protocol.arbitration is ArbitrationStrategy.MAJORITY:
        expected.append("arbitration='majority' is not executed")
    assert executed_protocol_violations(protocol) == tuple(expected)
    team = _team(protocol)
    with pytest.raises(UnexecutedProtocolError) as guard:
        require_executed_team(team)
    assert guard.value.violations == tuple(expected)
    workflow = WorkflowBlueprint(
        name="vote-admission",
        nodes=(
            WorkflowNodeSpec(
                key="team-node",
                role="orchestrator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "team", "mas_team": team.model_dump(mode="json")},
            ),
        ),
    )
    with pytest.raises(WorkflowAdmissionError, match=r"invalid|retired"):
        validate_workflow_blueprint(workflow)


def test_pipeline_topology_is_executed() -> None:
    # S94 widened the executed envelope by exactly one topology (lock-step with
    # PipelineStrategy); a TEAM/PIPELINE team is now within the envelope.
    assert executed_protocol_violations(
        CollaborationProtocol(topology=CollaborationTopology.PIPELINE)
    ) == ()
    require_executed_team(
        _team(CollaborationProtocol(topology=CollaborationTopology.PIPELINE))
    )


def test_autonomous_orchestration_and_summary_aggregation_are_executed() -> None:
    # The historical grammar remains interpretable; it no longer grants new
    # execution authority. New permission is checked separately by Control.
    autonomous = CollaborationProtocol(
        orchestration="autonomous", aggregation=AggregationStrategy.COORDINATOR_SUMMARY
    )
    assert executed_protocol_violations(autonomous) == ()
    require_executed_team(_team(autonomous))
    assert "coordinator" not in {topology.value for topology in CollaborationTopology}

    from hydramind.control import WorkflowNodeSpec
    from hydramind.control.execution_authority import validate_node_execution_authority
    from hydramind.control.states import SessionOrchestration
    from hydramind.control.workflow_contract import WorkflowAdmissionError

    node = WorkflowNodeSpec(key="old-hub", role="coordinator", config={
        "execution_mode": "team", "mas_team": _team(autonomous).model_dump(mode="json"),
    })
    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        validate_node_execution_authority(node, SessionOrchestration.DECLARED)


def test_workspace_is_a_scope_marker_with_no_executable_refs() -> None:
    # S102 (execute-or-remove): SharedWorkspace.artifact_refs/memory_refs were
    # REMOVED (collaboration flows through the message-passing interaction seam, not
    # workspace references), so a workspace no longer affects the executed envelope.
    assert not hasattr(SharedWorkspace(id="w"), "artifact_refs")
    assert not hasattr(SharedWorkspace(id="w"), "memory_refs")
    require_executed_team(_team(CollaborationProtocol(), workspace=SharedWorkspace(id="w")))


def test_require_executed_team_passes_for_executed_team() -> None:
    require_executed_team(_team(CollaborationProtocol()))


def test_require_executed_team_fails_closed_for_debate() -> None:
    # PLAN-20260809-001 WP1 group D reversed S100 for DEBATE: the mode is still
    # declared in the ontology (the enum value stays) but fails closed everywhere
    # ``require_executed_team`` guards — projection, workflow admission, executor.
    with pytest.raises(UnexecutedProtocolError, match="mode='debate' is not executed"):
        require_executed_team(_team(CollaborationProtocol(mode=CollaborationMode.DEBATE)))
