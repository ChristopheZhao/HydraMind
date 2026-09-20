"""Kernel scheduler tests (S91): broadcast ordering, completion, loud-fail."""

from __future__ import annotations

import pytest

from hydramind.kernel import Interaction, Message, Turn, TurnStatus, select_next_turn
from hydramind.kernel.scheduler import (
    _STRATEGIES,
    AdaptiveRecipeError,
    BroadcastStrategy,
    CoordinatorStrategy,
    PipelineStrategy,
    VoteStrategy,
    select_strategy,
)
from hydramind.mas import (
    AggregationStrategy,
    ArbitrationStrategy,
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    UnexecutedProtocolError,
    executed_protocol_violations,
)
from hydramind.mas.capability import (
    EXECUTED_MODE_TOPOLOGY_PAIRS,
    EXECUTED_MODES,
    EXECUTED_TOPOLOGIES,
)


def _interaction(turns: tuple[Turn, ...] = ()) -> Interaction:
    return Interaction(
        id="i1",
        team_id="team",
        member_ids=("writer", "reviewer"),
        protocol=CollaborationProtocol(),
        turns=turns,
    )


def _pipeline_interaction(
    turns: tuple[Turn, ...] = (), messages: tuple[Message, ...] = ()
) -> Interaction:
    return Interaction(
        id="i1",
        team_id="team",
        member_ids=("writer", "reviewer"),
        protocol=CollaborationProtocol(topology=CollaborationTopology.PIPELINE),
        turns=turns,
        messages=messages,
    )


def test_broadcast_schedules_members_in_declared_order() -> None:
    interaction = _interaction()
    first = select_next_turn(interaction)
    assert first is not None
    assert first.agent_id == "writer"
    assert first.index == 0


def test_broadcast_advances_to_next_unacted_member() -> None:
    interaction = _interaction(
        turns=(Turn(index=0, agent_id="writer", status=TurnStatus.COMPLETED),)
    )
    nxt = select_next_turn(interaction)
    assert nxt is not None
    assert nxt.agent_id == "reviewer"
    assert nxt.index == 1


def test_broadcast_completes_when_all_members_acted() -> None:
    interaction = _interaction(
        turns=(
            Turn(index=0, agent_id="writer", status=TurnStatus.COMPLETED),
            Turn(index=1, agent_id="reviewer", status=TurnStatus.COMPLETED),
        )
    )
    assert select_next_turn(interaction) is None


def test_single_member_broadcast_is_degenerate() -> None:
    interaction = Interaction(id="i1", team_id="team", member_ids=("solo",))
    turn = select_next_turn(interaction)
    assert turn is not None and turn.agent_id == "solo"
    done = interaction.model_copy(
        update={"turns": (Turn(index=0, agent_id="solo"),)}
    )
    assert select_next_turn(done) is None


def test_select_strategy_returns_broadcast_for_executed_protocol() -> None:
    assert isinstance(select_strategy(CollaborationProtocol()), BroadcastStrategy)


def test_select_strategy_returns_pipeline_for_pipeline_protocol() -> None:
    strategy = select_strategy(
        CollaborationProtocol(topology=CollaborationTopology.PIPELINE)
    )
    assert isinstance(strategy, PipelineStrategy)


def test_pipeline_schedules_members_in_declared_order_and_completes() -> None:
    interaction = _pipeline_interaction()
    first = select_next_turn(interaction)
    assert first is not None and first.agent_id == "writer"
    advanced = _pipeline_interaction(
        turns=(Turn(index=0, agent_id="writer", status=TurnStatus.COMPLETED),)
    )
    nxt = select_next_turn(advanced)
    assert nxt is not None and nxt.agent_id == "reviewer"
    done = _pipeline_interaction(
        turns=(
            Turn(index=0, agent_id="writer", status=TurnStatus.COMPLETED),
            Turn(index=1, agent_id="reviewer", status=TurnStatus.COMPLETED),
        )
    )
    assert select_next_turn(done) is None


def test_pipeline_visible_messages_are_accumulated_but_broadcast_are_empty() -> None:
    prior = Message(id="m0", interaction_id="i1", sender="writer", content="draft")
    pipeline = _pipeline_interaction(messages=(prior,))
    pipeline_turn = select_next_turn(pipeline)
    assert pipeline_turn is not None
    pipeline_strategy = select_strategy(pipeline.protocol)
    # PIPELINE: member N reads accumulated prior-turn messages.
    assert pipeline_strategy.visible_messages(pipeline, pipeline_turn) == (prior,)
    # BROADCAST: members stay independent — no peer context.
    broadcast = _interaction()
    broadcast_turn = select_next_turn(broadcast)
    assert broadcast_turn is not None
    broadcast_strategy = select_strategy(broadcast.protocol)
    assert broadcast_strategy.visible_messages(broadcast, broadcast_turn) == ()


def _coordinator_interaction(
    turns: tuple[Turn, ...] = (), messages: tuple[Message, ...] = ()
) -> Interaction:
    return Interaction(
        id="i1",
        team_id="team",
        member_ids=("writer", "reviewer", "lead"),
        protocol=CollaborationProtocol(
            topology=CollaborationTopology.COORDINATOR, coordinator_id="lead"
        ),
        turns=turns,
        messages=messages,
    )


def test_select_strategy_returns_coordinator_for_coordinator_protocol() -> None:
    strategy = select_strategy(
        CollaborationProtocol(
            topology=CollaborationTopology.COORDINATOR, coordinator_id="lead"
        )
    )
    assert isinstance(strategy, CoordinatorStrategy)


@pytest.mark.parametrize(
    "turns",
    [
        (),
        (Turn(index=0, agent_id="lead", status=TurnStatus.COMPLETED),),
        (
            Turn(index=0, agent_id="writer", status=TurnStatus.COMPLETED),
            Turn(index=1, agent_id="reviewer", status=TurnStatus.COMPLETED),
        ),
    ],
)
def test_coordinator_recipe_never_takes_its_next_actor_from_the_scheduler(
    turns: tuple[Turn, ...],
) -> None:
    # PLAN-20260809-001 WP2a: TEAM/COORDINATOR is coordinator-driven. Member
    # order and turn count are not a decision source; asking the scheduler for
    # the next actor fails closed instead of inventing "workers first".
    interaction = _coordinator_interaction(turns=turns)
    with pytest.raises(AdaptiveRecipeError, match="coordinator's recorded decision"):
        select_next_turn(interaction)
    with pytest.raises(AdaptiveRecipeError):
        CoordinatorStrategy().next_turn(interaction)


def test_coordinator_sees_all_peers_but_workers_are_independent() -> None:
    # The scheduler's visibility boundary: the coordinator reads every committed
    # message; a worker is granted nothing by the scheduler. What a worker DOES
    # read (its assign + context_refs originals) is relayed by the coordinator's
    # recorded decision in the orchestration runtime (WP2b), not decided here.
    a = Message(id="m0", interaction_id="i1", sender="lead", content="assign writer")
    w = Message(id="m1", interaction_id="i1", sender="writer", content="draft")
    interaction = _coordinator_interaction(
        turns=(
            Turn(index=0, agent_id="lead", status=TurnStatus.COMPLETED),
            Turn(index=1, agent_id="writer", status=TurnStatus.COMPLETED),
        ),
        messages=(a, w),
    )
    strategy = select_strategy(interaction.protocol)
    coordinator_turn = Turn(index=2, agent_id="lead", status=TurnStatus.PENDING)
    # Coordinator reads every committed message (its own assignment and the return).
    assert strategy.visible_messages(interaction, coordinator_turn) == (a, w)
    # A worker turn sees no peer context.
    worker_turn = Turn(index=1, agent_id="writer", status=TurnStatus.PENDING)
    assert strategy.visible_messages(interaction, worker_turn) == ()


def test_debate_is_not_dispatched_and_has_no_strategy() -> None:
    # PLAN-20260809-001 WP1 group D: DEBATE left the executed envelope. There is
    # no DebateStrategy class, no dispatch entry, and select_strategy fails
    # closed on the MODE (not merely on a mode/topology pairing).
    import hydramind.kernel.scheduler as scheduler_module

    assert not hasattr(scheduler_module, "DebateStrategy")
    assert all(mode is not CollaborationMode.DEBATE for mode, _ in _STRATEGIES)
    protocol = CollaborationProtocol(
        mode=CollaborationMode.DEBATE,
        topology=CollaborationTopology.BROADCAST,
    )
    assert executed_protocol_violations(protocol) == ("mode='debate' is not executed",)
    with pytest.raises(UnexecutedProtocolError, match="mode='debate' is not executed"):
        select_strategy(protocol)


def _vote_interaction(turns: tuple[Turn, ...] = ()) -> Interaction:
    return Interaction(
        id="i1",
        team_id="team",
        member_ids=("a", "b", "c"),
        protocol=CollaborationProtocol(
            mode=CollaborationMode.VOTE,
            topology=CollaborationTopology.BROADCAST,
            aggregation=AggregationStrategy.VOTE,
            arbitration=ArbitrationStrategy.MAJORITY,
        ),
        turns=turns,
    )


def test_select_strategy_returns_vote_for_vote_protocol() -> None:
    assert isinstance(
        select_strategy(
            CollaborationProtocol(
                mode=CollaborationMode.VOTE,
                aggregation=AggregationStrategy.VOTE,
                arbitration=ArbitrationStrategy.MAJORITY,
            )
        ),
        VoteStrategy,
    )


def test_vote_each_member_acts_once_independently() -> None:
    interaction = _vote_interaction()
    first = select_next_turn(interaction)
    assert first is not None and first.agent_id == "a"
    strategy = select_strategy(interaction.protocol)
    # Voters are independent: no peer context.
    assert strategy.visible_messages(interaction, first) == ()
    done = _vote_interaction(
        turns=tuple(
            Turn(index=i, agent_id=m, status=TurnStatus.COMPLETED)
            for i, m in enumerate(("a", "b", "c"))
        )
    )
    assert select_next_turn(done) is None


def test_delegation_is_not_dispatched_and_has_no_strategy() -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION/COORDINATOR was the same
    # hub-and-spoke recipe as TEAM/COORDINATOR under a second label. Like DEBATE
    # (WP1 group D) it left the executed envelope: no DelegationStrategy class,
    # no dispatch entry, and select_strategy fails closed on the MODE.
    import hydramind.kernel.scheduler as scheduler_module

    assert not hasattr(scheduler_module, "DelegationStrategy")
    assert all(mode is not CollaborationMode.DELEGATION for mode, _ in _STRATEGIES)
    protocol = CollaborationProtocol(
        mode=CollaborationMode.DELEGATION,
        topology=CollaborationTopology.COORDINATOR,
        coordinator_id="boss",
    )
    assert executed_protocol_violations(protocol) == ("mode='delegation' is not executed",)
    with pytest.raises(UnexecutedProtocolError, match="mode='delegation' is not executed"):
        select_strategy(protocol)
    with pytest.raises(UnexecutedProtocolError, match="mode='delegation' is not executed"):
        select_next_turn(
            Interaction(
                id="i1",
                team_id="team",
                member_ids=("worker", "boss"),
                protocol=protocol,
            )
        )


def test_dispatch_table_is_lock_step_with_executed_envelope() -> None:
    # (a) every dispatched (mode, topology) is within the executed envelope.
    for mode, topology in _STRATEGIES:
        assert mode in EXECUTED_MODES
        assert topology in EXECUTED_TOPOLOGIES
    # (b) every executed mode and topology is dispatched by >=1 strategy
    # (no advertised-but-undispatched value).
    dispatched_modes = {mode for mode, _ in _STRATEGIES}
    dispatched_topologies = {topology for _, topology in _STRATEGIES}
    assert EXECUTED_MODES <= dispatched_modes
    assert EXECUTED_TOPOLOGIES <= dispatched_topologies
    assert frozenset(_STRATEGIES) == EXECUTED_MODE_TOPOLOGY_PAIRS


@pytest.mark.parametrize(
    "protocol",
    [
        # Unsupported (mode, topology) COMBOS. Every combination a validated
        # CollaborationProtocol can express is executed (VOTE forces BROADCAST),
        # so the pair clause is exercised on unvalidated instances: the scheduler
        # must still fail closed on them.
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
def test_select_strategy_fails_closed_for_unsupported_combo(
    protocol: CollaborationProtocol,
) -> None:
    assert executed_protocol_violations(protocol)
    with pytest.raises(UnexecutedProtocolError, match="mode/topology pair"):
        select_strategy(protocol)
