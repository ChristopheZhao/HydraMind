"""PLAN-20260809-001 WP2b — ownership closure over the production entry.

Every case drives the REAL production entry (``OrchestratorAgent.run_session
-> ExecutionHarness -> NativeTeamExecutor -> Control admission -> child
Harness -> GateResult -> Control commit``) over the hub team ``[C, A, B]`` from
``tests/orchestration/plan001_wp0r_support.py`` and asserts causal outcomes:

* the full three-decision trajectory ``assign(A) -> A -> assign(B, refs=[A])
  -> B -> conclude``: effect order, per-worker seeds (assign + relayed refs,
  never an unreferenced peer return), ``in_reply_to`` return edges, and the
  durable decisions/turns/messages sequence;
* resume from the recorded decisions after (a) the assign commit, (b) the
  worker commit, (c) the conclude commit — executing exactly the pending
  operation and never consulting a scheduler;
* the retired ``delegation`` label (D1-a) is rejected before any effect;
* static recipes keep their own visibility and carry no return edge.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.control import SessionStatus
from hydramind.control.interaction_state import durable_message_id
from hydramind.kernel.contracts import InteractionStatus
from hydramind.kernel.scheduler import CoordinatorStrategy
from hydramind.mas import AgentSpec, CollaborationProtocol, TeamSpec
from tests.orchestration.plan001_wp0r_support import (
    COORDINATOR,
    HUB_RECIPES,
    TEAM_COORDINATOR,
    TEAM_ID,
    WORKER_A,
    WORKER_B,
    assignment,
    conclude,
    default_output,
    durable_summary,
    hub_members,
    hub_team,
    open_hub_session,
    run_attempt,
    run_fresh_hub,
)

pytestmark = pytest.mark.asyncio


def _relay(target: str, refs: list[str], instruction: str = "build on the relayed context") -> str:
    return json.dumps(
        {"assignment": {"context_refs": refs, "instruction": instruction, "target": target}},
        sort_keys=True,
    )


def _seen(run: Any, actor: str) -> list[list[tuple[str, Any]]]:
    """Per episode of ``actor``: (sender, parsed-or-raw content) of every seed."""

    episodes: list[list[tuple[str, Any]]] = []
    for record in run.log.model_effects(actor):
        episode: list[tuple[str, Any]] = []
        for sender, content in record.peer_messages:
            try:
                episode.append((sender, json.loads(content)))
            except ValueError:
                episode.append((sender, content))
        episodes.append(episode)
    return episodes


# =============================================================================
# The full three-decision trajectory
# =============================================================================


@pytest.mark.parametrize("recipe", HUB_RECIPES)
async def test_three_decision_trajectory_matches_the_durable_sequence(recipe: str) -> None:
    """``assign(A) -> A -> assign(B, refs=[A]) -> B -> conclude`` end to end."""

    hub = await open_hub_session(hub_team(recipe))
    a_message = durable_message_id(hub.interaction_id, 1, WORKER_A)
    relay_b = _relay(WORKER_B, [a_message])
    run = await run_attempt(
        hub,
        script={COORDINATOR: [assignment(WORKER_A), relay_b, conclude("both accepted")]},
    )
    interaction = await hub.interaction()
    assert run.error is None and interaction is not None

    # Effect order: every model effect is preceded by its own admission and
    # child episode, in the coordinator-first hub trajectory.
    assert run.log.model_actors() == (COORDINATOR, WORKER_A, COORDINATOR, WORKER_B, COORDINATOR)
    admitted = [(r.actor, r.turn_index) for r in run.log.of_kind("admit")]
    episodes = [(r.actor, r.turn_index) for r in run.log.of_kind("child_episode")]
    expected_turns = [(COORDINATOR, 0), (WORKER_A, 1), (COORDINATOR, 2), (WORKER_B, 3), (COORDINATOR, 4)]
    assert admitted == expected_turns and episodes == expected_turns
    kinds = [r.kind for r in run.log.records if r.kind in {"admit", "child_episode", "model"}]
    assert kinds == ["admit", "child_episode", "model"] * 5

    # Worker seeds: A reads only its assign; B reads its assign AND A's return
    # because the coordinator relayed it by reference — in the listed order.
    assert _seen(run, WORKER_A) == [[(COORDINATOR, json.loads(assignment(WORKER_A)))]]
    assert _seen(run, WORKER_B) == [
        [(COORDINATOR, json.loads(relay_b)), (WORKER_A, default_output(WORKER_A))],
    ]
    # The hub reads every committed message, episode by episode.
    assert [[sender for sender, _ in episode] for episode in _seen(run, COORDINATOR)] == [
        [],
        [COORDINATOR, WORKER_A],
        [COORDINATOR, WORKER_A, COORDINATOR, WORKER_B],
    ]

    # Durable sequence: turns, decisions, messages and return edges agree.
    c0 = durable_message_id(hub.interaction_id, 0, COORDINATOR)
    c2 = durable_message_id(hub.interaction_id, 2, COORDINATOR)
    assert interaction.status is InteractionStatus.COMPLETED
    assert [(t.turn_index, t.agent_id, t.status.value) for t in interaction.turns] == [
        (0, COORDINATOR, "completed"),
        (1, WORKER_A, "completed"),
        (2, COORDINATOR, "completed"),
        (3, WORKER_B, "completed"),
        (4, COORDINATOR, "completed"),
    ]
    assert [(d.producer_turn_index, d.kind, d.target_agent_id) for d in interaction.decisions] == [
        (0, "assign", WORKER_A),
        (2, "assign", WORKER_B),
        (4, "conclude", None),
    ]
    assert [(m.id, m.sender, m.in_reply_to) for m in interaction.messages] == [
        (c0, COORDINATOR, None),
        (a_message, WORKER_A, c0),
        (c2, COORDINATOR, None),
        (durable_message_id(hub.interaction_id, 3, WORKER_B), WORKER_B, c2),
        (durable_message_id(hub.interaction_id, 4, COORDINATOR), COORDINATOR, None),
    ]
    assert json.loads(interaction.messages[2].content) == json.loads(relay_b)
    for fact in interaction.decisions:
        producer = interaction.turn_by_index(fact.producer_turn_index)
        assert producer is not None
        assert fact.producer_outcome_digest == producer.admitted_outcome_digest
    if recipe == TEAM_COORDINATOR:
        assert interaction.outcome is not None and interaction.outcome.coordinator is not None
        assert interaction.outcome.coordinator.summary == "both accepted"
    else:
        assert interaction.outcome is None
    session = await hub.service.get_session(hub.session_id)
    assert session.status is SessionStatus.COMPLETED


async def test_unreferenced_peer_return_is_never_relayed_to_a_worker() -> None:
    """Without a context_ref, B's seed is the assign alone (R-06 on the hub)."""

    _hub, run = await run_fresh_hub(
        hub_team(TEAM_COORDINATOR),
        script={COORDINATOR: [assignment(WORKER_A), assignment(WORKER_B), conclude()]},
    )
    assert run.error is None
    assert _seen(run, WORKER_B) == [[(COORDINATOR, json.loads(assignment(WORKER_B)))]]


async def test_relay_of_an_uncommitted_ref_is_rejected_with_zero_worker_effects() -> None:
    """A ref that is not a committed message fails the coordinator's commit (R-03)."""

    hub = await open_hub_session(hub_team(TEAM_COORDINATOR))
    bogus = durable_message_id(hub.interaction_id, 7, WORKER_A)
    run = await run_attempt(hub, script={COORDINATOR: [_relay(WORKER_B, [bogus])]})
    interaction = await hub.interaction()

    assert run.error is None and run.decision is not None
    assert run.decision.kind.value == "fail"
    assert "context_ref" in (run.decision.error or "")
    assert run.log.worker_model_actors() == ()
    assert interaction is not None and interaction.decisions == () and interaction.messages == ()


# =============================================================================
# Resume from the recorded decisions (R-07 a/b/c), never from a scheduler
# =============================================================================


@pytest.fixture
def scheduler_untouched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count every scheduler next-actor call; a resume must make none."""

    calls: list[str] = []
    original = CoordinatorStrategy.next_turn

    def counting(self: CoordinatorStrategy, interaction: Any) -> Any:
        calls.append(interaction.id)
        return original(self, interaction)

    monkeypatch.setattr(CoordinatorStrategy, "next_turn", counting)
    return calls


async def test_resume_after_assign_commit_runs_exactly_the_assigned_worker(
    scheduler_untouched: list[str],
) -> None:
    hub = await open_hub_session(hub_team(TEAM_COORDINATOR))
    first = await run_attempt(
        hub,
        script={COORDINATOR: [assignment(WORKER_B)]},
        crash_actors={WORKER_B},
        owner="attempt-1",
    )
    assert first.error is not None
    crashed = durable_summary(await hub.interaction())
    assert crashed["turns"] == ((0, COORDINATOR, "completed"), (1, WORKER_B, "pending"))
    await hub.recover_after_crash()

    resumed = await run_attempt(hub, script={COORDINATOR: [conclude("b accepted")]}, owner="attempt-2")
    interaction = await hub.interaction()

    assert resumed.error is None
    assert resumed.log.model_actors() == (WORKER_B, COORDINATOR)
    assert [(r.actor, r.turn_index) for r in resumed.log.of_kind("admit")] == [
        (WORKER_B, 1),
        (COORDINATOR, 2),
    ]
    assert _seen(resumed, WORKER_B) == [[(COORDINATOR, json.loads(assignment(WORKER_B)))]]
    assert interaction is not None and interaction.status is InteractionStatus.COMPLETED
    assert interaction.recovered_from_turn_index == 1
    assert [m.in_reply_to for m in interaction.messages] == [
        None, durable_message_id(hub.interaction_id, 0, COORDINATOR), None,
    ]
    assert scheduler_untouched == []


async def test_resume_after_worker_commit_returns_to_the_coordinator(
    scheduler_untouched: list[str],
) -> None:
    hub = await open_hub_session(hub_team(TEAM_COORDINATOR))
    first = await run_attempt(
        hub,
        script={COORDINATOR: [assignment(WORKER_A)]},
        crash_before_admission_at={(COORDINATOR, 2)},
        owner="attempt-1",
    )
    assert first.error is not None
    assert first.log.model_actors() == (COORDINATOR, WORKER_A)
    crashed = durable_summary(await hub.interaction())
    assert crashed["turns"] == ((0, COORDINATOR, "completed"), (1, WORKER_A, "completed"))
    await hub.recover_after_crash()

    resumed = await run_attempt(hub, script={COORDINATOR: [conclude("a accepted")]}, owner="attempt-2")
    interaction = await hub.interaction()

    assert resumed.error is None
    assert resumed.log.model_actors() == (COORDINATOR,)
    assert [(r.actor, r.turn_index) for r in resumed.log.of_kind("admit")] == [(COORDINATOR, 2)]
    # The resumed coordinator reads the committed assign and A's return.
    assert [[sender for sender, _ in episode] for episode in _seen(resumed, COORDINATOR)] == [
        [COORDINATOR, WORKER_A],
    ]
    assert interaction is not None and interaction.status is InteractionStatus.COMPLETED
    assert interaction.recovered_from_turn_index == 2
    assert [m.sender for m in interaction.messages] == [COORDINATOR, WORKER_A, COORDINATOR]
    assert scheduler_untouched == []


async def test_resume_after_conclude_commits_completion_without_any_child_effect(
    scheduler_untouched: list[str],
) -> None:
    hub = await open_hub_session(hub_team(TEAM_COORDINATOR))
    first = await run_attempt(
        hub,
        script={COORDINATOR: [assignment(WORKER_A), conclude("concluded before the crash")]},
        crash_before_completion=True,
        owner="attempt-1",
    )
    assert first.error is not None
    assert first.log.model_actors() == (COORDINATOR, WORKER_A, COORDINATOR)
    crashed = durable_summary(await hub.interaction())
    assert crashed["status"] == "running"
    assert crashed["decisions"] == ((0, "assign", WORKER_A), (2, "conclude", None))
    await hub.recover_after_crash()

    resumed = await run_attempt(hub, owner="attempt-2")
    interaction = await hub.interaction()

    assert resumed.error is None and resumed.decision is not None
    assert resumed.log.model_actors() == ()
    assert resumed.log.of_kind("admit") == () and resumed.log.of_kind("child_episode") == ()
    assert [r.actor for r in resumed.log.of_kind("complete")] == ["completion"]
    assert interaction is not None and interaction.status is InteractionStatus.COMPLETED
    assert interaction.outcome is not None and interaction.outcome.coordinator is not None
    assert interaction.outcome.coordinator.summary == "concluded before the crash"
    assert durable_summary(interaction)["turns"] == crashed["turns"]
    session = await hub.service.get_session(hub.session_id)
    assert session.status is SessionStatus.COMPLETED
    assert scheduler_untouched == []


# =============================================================================
# D1-a: the delegation label is rejected before any effect
# =============================================================================


async def test_delegation_label_is_rejected_before_any_child_effect() -> None:
    team = TeamSpec(
        id=TEAM_ID,
        members=hub_members(COORDINATOR, WORKER_A, WORKER_B),
        protocol=CollaborationProtocol(
            mode="delegation", topology="coordinator", aggregation="collect", coordinator_id=COORDINATOR
        ),
    )
    with pytest.raises(ValueError, match="mode='delegation' is not executed"):
        await open_hub_session(team)


# =============================================================================
# Static recipes: visibility and return edge unchanged
# =============================================================================


@pytest.mark.parametrize("topology", ["broadcast", "pipeline"])
async def test_static_recipes_keep_their_visibility_and_carry_no_return_edge(topology: str) -> None:
    team = TeamSpec(
        id=f"static-{topology}",
        members=hub_members("m1", "m2", "m3"),
        protocol=CollaborationProtocol(mode="team", topology=topology),
    )
    hub, run = await run_fresh_hub(team)
    interaction = await hub.interaction()

    assert run.error is None and interaction is not None
    assert run.log.model_actors() == ("m1", "m2", "m3")
    if topology == "pipeline":
        assert run.log.peer_senders_seen_by("m3") == (("m1", "m2"),)
    else:
        assert run.log.peer_senders_seen_by("m3") == ((),)
    assert [m.in_reply_to for m in interaction.messages] == [None, None, None]
    assert interaction.decisions == ()
    assert AgentSpec(id="m1", role="m1") in team.members
