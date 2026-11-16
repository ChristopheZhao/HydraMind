"""Main-owned assignments/dependencies and exact resume replace nested hub authority."""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.control import AttemptStatus, RuntimeDecisionKind, SessionStatus
from hydramind.mas import AgentSpec, CollaborationProtocol, TeamSpec
from hydramind.orchestration import GoalSpec, collaboration_runtime
from tests.main_assignment_support import (
    add,
    main_agent,
    model_roles,
    plan,
    rebuild_at_boundary,
    run_main_trajectory,
    visible,
)
from tests.orchestration.plan001_wp0r_support import (
    HUB_RECIPES,
    TEAM_ID,
    WORKER_A,
    WORKER_B,
    hub_members,
    open_hub_session,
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


def _full_seeds(run: Any, actor: str) -> list[list[tuple[str, str, Any]]]:
    """Per episode of ``actor``: (role, sender, parsed-or-raw content) of EVERY seed message."""

    episodes: list[list[tuple[str, str, Any]]] = []
    for episode in run.log.messages_seen_by(actor):
        parsed: list[tuple[str, str, Any]] = []
        for role, sender, content in episode:
            try:
                parsed.append((role, sender, json.loads(content)))
            except ValueError:
                parsed.append((role, sender, content))
        episodes.append(parsed)
    return episodes




@pytest.mark.parametrize("recipe", HUB_RECIPES)
async def test_three_decision_trajectory_matches_the_durable_sequence(recipe: str) -> None:
    run = await run_main_trajectory(WORKER_A, following=WORKER_B, relay=True)
    assert model_roles(run) == ("planner", WORKER_A, "planner", WORKER_B, "planner")
    assert run.session.status is SessionStatus.COMPLETED
    assert [fact.kind.value for fact in run.session.decisions] == ["plan", "revise", "complete"]
    assert run.session.decision_rounds_used == 3
    assert run.session.workflow_blueprint.node_spec("second").requires == ("first",)
    assert run.first_output in visible(run.provider.invocations[3])
    assert run.session.durable_interactions == {}
    for key, actor in (("first", WORKER_A), ("second", WORKER_B)):
        [actual] = run.session.nodes[key].attempts
        assert actual.node_spec_snapshot.role == actor and actual.status is AttemptStatus.SUCCEEDED
        assert actual.admitted_outcome_digest == actual.admitted_outcome.canonical_digest()
        assert actual.committed_gate_result is not None
        assert actual.episode_receipt.trace.execution_id == actual.id
        assert actual.episode_receipt.trace.assignment_id == actual.assignment_id
        assert actual.admitted_outcome.source_receipt_digest == actual.episode_receipt_digest
    first_feedback = json.loads(run.provider.invocations[2]["messages"][0].content)["node_facts"]
    feedback = json.loads(run.provider.invocations[-1]["messages"][0].content)["node_facts"]
    assert {fact["node_key"] for fact in [*first_feedback, *feedback]} == {"first", "second"}
    assert run.first_output in json.dumps(first_feedback)



async def test_unreferenced_peer_return_is_never_relayed_to_a_worker() -> None:
    run = await run_main_trajectory(WORKER_A, following=WORKER_B, relay=False)
    assert model_roles(run) == ("planner", WORKER_A, "planner", WORKER_B, "planner")
    assert run.session.workflow_blueprint.node_spec("second").requires == ()
    assert run.first_output not in visible(run.provider.invocations[3])
    assert run.first_output in json.dumps(json.loads(run.provider.invocations[2]["messages"][0].content)["node_facts"])



async def test_relay_of_an_uncommitted_ref_is_rejected_with_zero_worker_effects() -> None:
    invalid = add(WORKER_B, requires=("uncommitted-peer",))
    run = main_agent([plan(WORKER_A), "committed A", invalid, invalid], max_rounds=3)
    session = await run.agent.start_goal(GoalSpec(objective="Only explicit committed dependencies are usable"))
    driver = await run.agent._agent_for_session(session.id)
    await driver.run_session(session.id)
    before = await run.service.get_session(session.id)
    result = await run.agent.run_session(session.id)
    after = await run.service.get_session(session.id)
    assert result.kind is RuntimeDecisionKind.FAIL
    assert model_roles(run) == ("planner", WORKER_A, "planner", "planner")
    assert WORKER_B not in model_roles(run)
    assert after.workflow_blueprint == before.workflow_blueprint
    assert after.workflow_digest == before.workflow_digest
    assert after.nodes == before.nodes and after.durable_interactions == before.durable_interactions
    assert after.decisions == before.decisions and after.effect_requests == before.effect_requests
    assert after.decision_rounds_used == 3





@pytest.fixture
def enablement_resolved(monkeypatch: pytest.MonkeyPatch) -> list[frozenset[str]]:
    """Record every enabled set the runtime resolves through ``protocol_semantics``.

    WP4a replaces the retired scheduler seam (whose ``next_turn`` a resume had
    to leave untouched) with ONE entry point: each loop step is exactly one
    ``enabled_slots`` call over the reloaded facts, and the actors that ran are
    exactly the singletons it returned.
    """

    calls: list[frozenset[str]] = []
    original = collaboration_runtime.enabled_slots

    def recording(protocol: Any, members: Any, facts: Any) -> frozenset[str]:
        enabled = original(protocol, members, facts)
        calls.append(enabled)
        return enabled

    monkeypatch.setattr(collaboration_runtime, "enabled_slots", recording)
    return calls


async def test_resume_after_assign_commit_runs_exactly_the_assigned_worker(
    enablement_resolved: list[frozenset[str]],
) -> None:
    first, before, rebuilt = await rebuild_at_boundary(WORKER_B, after_worker=False)
    assert model_roles(first) == ("planner",)
    assert before.nodes["first"].attempts == []
    assert model_roles(rebuilt) == (WORKER_B, "planner")
    assert rebuilt.session.decisions[0] == before.decisions[0]
    assert rebuilt.session.status is SessionStatus.COMPLETED
    assert enablement_resolved == []  # neutral TEAM enablement is not main authority



async def test_resume_after_worker_commit_returns_to_the_orchestrator(
    enablement_resolved: list[frozenset[str]],
) -> None:
    first, before, rebuilt = await rebuild_at_boundary(WORKER_A, after_worker=True)
    assert model_roles(first) == ("planner", WORKER_A)
    assert model_roles(rebuilt) == ("planner",)
    assert rebuilt.session.durable_interactions == before.durable_interactions
    assert rebuilt.session.effect_requests == before.effect_requests
    main_input = json.loads(rebuilt.provider.invocations[0]["messages"][0].content)
    assert "committed result of " + WORKER_A in json.dumps(main_input["node_facts"])
    assert rebuilt.session.status is SessionStatus.COMPLETED
    assert enablement_resolved == []



async def test_resume_after_conclude_commits_completion_without_any_child_effect(
    enablement_resolved: list[frozenset[str]],
) -> None:
    run = await run_main_trajectory(WORKER_A)
    before = run.session.model_dump(mode="json")
    rebuilt = main_agent([], store=run.store)
    result = await rebuilt.agent.run_session(run.session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    assert model_roles(rebuilt) == ()
    assert (await rebuilt.service.get_session(run.session.id)).model_dump(mode="json") == before





async def test_delegation_label_is_rejected_before_any_child_effect() -> None:
    team = TeamSpec(
        id=TEAM_ID,
        members=hub_members(WORKER_A, WORKER_B),
        protocol=CollaborationProtocol(mode="delegation", aggregation="collect"),
    )
    with pytest.raises(ValueError, match="mode='delegation' is not executed"):
        await open_hub_session(team)




@pytest.mark.parametrize("topology", ["broadcast", "pipeline"])
async def test_static_recipes_keep_their_visibility_and_carry_no_return_edge(topology: str) -> None:
    team = TeamSpec(
        id=f"static-{topology}",
        members=hub_members("m1", "m2", "m3"),
        protocol=CollaborationProtocol(mode="team", topology=topology),
    )
    hub, run = await run_fresh_hub(team)
    interaction = await hub.interaction()

    assert run.error is None and run.runtime_error is None and interaction is not None
    assert run.log.model_actors() == ("m1", "m2", "m3")
    if topology == "pipeline":
        assert run.log.peer_senders_seen_by("m3") == (("m1", "m2"),)
    else:
        assert run.log.peer_senders_seen_by("m3") == ((),)
    assert [m.in_reply_to for m in interaction.messages] == [None, None, None]
    assert interaction.decisions == ()
    assert AgentSpec(id="m1", role="m1") in team.members
