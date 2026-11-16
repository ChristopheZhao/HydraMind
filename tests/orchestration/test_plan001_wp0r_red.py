"""WP0R guarantees on the session main; retired hub facts remain explicit history."""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.control import (
    AttemptStatus,
    InMemorySessionStore,
    SessionService,
    SessionStatus,
)
from hydramind.control.interaction_state import InteractionStatus, TurnStatus
from hydramind.control.states import NodeStatus, SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError, validate_workflow_blueprint
from hydramind.mas import (
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    TeamSpec,
    require_executed_team,
)
from hydramind.orchestration import GoalSpec, ModelGoalPlanner
from hydramind.orchestration.builtin_prompts import planner as planner_prompts
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.testing import MockProvider, ScriptedTurn
from tests.control.test_plan001_coordination_decision import (
    act as historical_act,
)
from tests.control.test_plan001_coordination_decision import (
    admit as real_child_admit,
)
from tests.control.test_plan001_coordination_decision import (
    commit as historical_commit,
)
from tests.control.test_plan001_coordination_decision import (
    complete as historical_complete,
)
from tests.control.test_plan001_coordination_decision import (
    historical_claim,
    load_historical_hub,
)
from tests.main_assignment_support import (
    conclude_main,
    main_agent,
    model_roles,
    plan,
    rebuild_at_boundary,
    run_main_trajectory,
    visible,
)
from tests.orchestration.plan001_wp0r_support import (
    HUB_RECIPES,
    ORCHESTRATOR,
    WORKER_A,
    WORKER_B,
    WORKERS,
    assignment,
    blueprint,
    conclude,
    durable_summary,
    hub_members,
    run_fresh_hub,
)

pytestmark = pytest.mark.asyncio


def _facts(**facts: Any) -> dict[str, Any]:
    """Assertion payload: the Agent decision next to the observed trajectory."""

    return facts




@pytest.mark.parametrize("recipe", HUB_RECIPES)
async def test_control_base_trajectory_follows_the_coordinator_decisions(recipe: str) -> None:
    run = await run_main_trajectory(WORKER_B)
    assert model_roles(run) == ("planner", WORKER_B, "planner")
    assert run.session.status is SessionStatus.COMPLETED
    assert [fact.kind.value for fact in run.session.decisions] == ["plan", "complete"]
    assert run.session.durable_interactions == {}
    [actual] = run.session.nodes["first"].attempts
    assert actual.node_spec_snapshot.role == WORKER_B
    assert actual.assignment_id == run.session.decisions[0].id
    assert actual.episode_receipt.trace.execution_id == actual.id





async def test_r01_first_child_effect_is_the_coordinator() -> None:
    run = await run_main_trajectory(WORKER_A)
    assert model_roles(run) == ("planner", WORKER_A, "planner")
    assert run.session.decisions[0].kind.value == "plan"
    assert run.session.durable_interactions == {}
    assert all(attempt.node_spec_snapshot.role != ORCHESTRATOR
               for node in run.session.nodes.values() for attempt in node.attempts)





@pytest.mark.parametrize("recipe", HUB_RECIPES)
@pytest.mark.parametrize("target", WORKERS)
async def test_r02_assignment_target_selects_the_only_worker(recipe: str, target: str) -> None:
    run = await run_main_trajectory(target)
    assert tuple(role for role in model_roles(run) if role != "planner") == (target,)
    assert [node.role for node in run.session.workflow_blueprint.nodes] == [target]
    assert run.session.durable_interactions == {}
    [actual] = run.session.nodes["first"].attempts
    assert actual.node_spec_snapshot.role == target
    assert actual.episode_receipt.trace.execution_id == actual.id





@pytest.mark.parametrize(
    ("kind", "coordinator_output"),
    [
        ("empty", ""),
        ("malformed", "please have someone look at this (not a decision)"),
        ("unknown_member", assignment("worker_z")),
    ],
)
async def test_r03_missing_or_invalid_decision_yields_zero_worker_effects(
    kind: str, coordinator_output: str
) -> None:
    if kind == "unknown_member":
        # The retired TEAM roster is a historical fact contract. The session
        # main may create new AgentSpec values, so no closed-roster rule is added.
        from tests.control.test_plan001_coordination_decision import LEAD
        hub = await load_historical_hub()
        turn = await historical_claim(hub, 0, LEAD)
        before = await hub.snapshot()
        with pytest.raises(RuntimeError, match="not a declared member"):
            await historical_commit(hub, turn, coordinator_output)
        assert await hub.snapshot() == before
        interaction = await hub.interaction()
        assert interaction.messages == () and interaction.decisions == ()
        assert [(item.agent_id, item.status) for item in interaction.turns] == [(LEAD, TurnStatus.PENDING)]
        return
    # Malformed initial main output cannot admit a fallback worker or session.
    run = main_agent([coordinator_output])
    with pytest.raises(PlannerOutputError):
        await run.agent.start_goal(GoalSpec(objective="Do not invent a missing assignment"))
    assert model_roles(run) == ("planner",)
    assert await run.store.all_ids() == []




async def test_r04_subset_selection_returns_to_coordinator() -> None:
    run = await run_main_trajectory(WORKER_A)
    assert model_roles(run) == ("planner", WORKER_A, "planner")
    assert WORKER_B not in model_roles(run)
    main_feedback = json.loads(run.provider.invocations[-1]["messages"][0].content)
    assert run.first_output in json.dumps(main_feedback["node_facts"])
    assert [fact.kind.value for fact in run.session.decisions] == ["plan", "complete"]





async def test_r05_first_round_conclude_completes_without_worker_effects() -> None:
    from tests.control.test_plan001_coordination_decision import LEAD
    hub = await load_historical_hub()
    await historical_act(hub, 0, LEAD, conclude("nothing to delegate"))
    committed = await historical_complete(hub, "nothing to delegate")
    before = await hub.snapshot()
    assert [turn.agent_id for turn in committed.turns] == [LEAD]
    assert committed.outcome.coordinator.summary == "nothing to delegate"
    assert await historical_complete(hub, "nothing to delegate") == committed
    assert await hub.snapshot() == before
    with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
        await real_child_admit(hub, 1, LEAD)
    assert await hub.snapshot() == before





async def test_r06_delegate_does_not_read_peer_worker_output() -> None:
    run = await run_main_trajectory(WORKER_A, following=WORKER_B, relay=False)
    assert model_roles(run) == ("planner", WORKER_A, "planner", WORKER_B, "planner")
    worker_b_input = visible(run.provider.invocations[3])
    assert run.first_output not in worker_b_input
    assert run.session.workflow_blueprint.node_spec("second").requires == ()
    assert run.first_output in json.dumps(json.loads(run.provider.invocations[2]["messages"][0].content)["node_facts"])



async def test_r06_control_hub_workers_see_no_peer_output() -> None:
    run = await run_main_trajectory(WORKER_A, following=WORKER_B, relay=False)
    assert model_roles(run) == ("planner", WORKER_A, "planner", WORKER_B, "planner")
    assert run.first_output not in visible(run.provider.invocations[3])
    assert "committed result of " + WORKER_B not in visible(run.provider.invocations[1])
    first_facts = json.loads(run.provider.invocations[2]["messages"][0].content)["node_facts"]
    final_facts = json.loads(run.provider.invocations[-1]["messages"][0].content)["node_facts"]
    assert {fact["node_key"] for fact in [*first_facts, *final_facts]} == {"first", "second"}
    assert run.first_output in json.dumps(first_facts)
    assert "committed result of " + WORKER_B in json.dumps(final_facts)





async def test_r07_resume_after_assignment_commit_executes_only_the_assigned_worker() -> None:
    first, before, rebuilt = await rebuild_at_boundary(WORKER_B, after_worker=False)
    assert model_roles(first) == ("planner",)
    assert before.nodes["first"].attempts == []
    assert before.decision_rounds_used == 1
    assert model_roles(rebuilt) == (WORKER_B, "planner")
    assert rebuilt.session.status is SessionStatus.COMPLETED
    assert [fact.kind.value for fact in rebuilt.session.decisions] == ["plan", "complete"]



async def test_r07_resume_after_worker_commit_returns_to_coordinator() -> None:
    first, before, rebuilt = await rebuild_at_boundary(WORKER_A, after_worker=True)
    assert model_roles(first) == ("planner", WORKER_A)
    assert before.nodes["first"].status is NodeStatus.COMPLETED
    assert model_roles(rebuilt) == ("planner",)
    assert rebuilt.session.durable_interactions == before.durable_interactions
    assert rebuilt.session.effect_requests == before.effect_requests
    assert rebuilt.session.status is SessionStatus.COMPLETED



async def test_control_resume_reuses_committed_coordinator_turn_without_replay() -> None:
    first, before, rebuilt = await rebuild_at_boundary(WORKER_B, after_worker=False)
    assert model_roles(first) == ("planner",)
    assert model_roles(rebuilt) == (WORKER_B, "planner")
    assert rebuilt.session.decisions[0] == before.decisions[0]
    assert rebuilt.session.decision_rounds_used == 2
    assert len(rebuilt.session.nodes["first"].attempts) == 1
    assert rebuilt.session.durable_interactions == {}
    [actual] = rebuilt.session.nodes["first"].attempts
    assert actual.node_spec_snapshot.role == WORKER_B
    assert actual.assignment_id == before.decisions[0].id
    assert actual.episode_receipt.trace.execution_id == actual.id





async def _tamper_coordinator_message(hub: Any, **updates: Any) -> None:
    """Corrupt the only durable carrier of the orchestrator's decision."""

    session = await hub.service.get_session(hub.session_id)
    interaction = session.durable_interactions[hub.interaction_id]
    messages = tuple(
        message.model_copy(update=updates) if message.sender == ORCHESTRATOR else message
        for message in interaction.messages
    )
    session.durable_interactions[hub.interaction_id] = interaction.model_copy(
        update={"messages": messages}
    )
    await hub.store.put(session)


@pytest.mark.parametrize(
    "binding_fault",
    [
        # GREEN since PLAN-001 WP2a — premise migration, assertions preserved.
        # WP0R let assignment(worker_z) become a durable fact and killed the
        # parent while admitting worker_a; after WP2a the non-member target
        # never becomes a fact (Control rejects the coordinator's commit with
        # zero writes) and no worker admission follows, so that crash window
        # does not exist. The case now observes that rejection directly.
        "unknown_member",
        # GREEN since PLAN-001 WP2a: the stored fact is re-bound to its producer
        # turn/message/outcome at worker admission, before any effect.
        "cross_interaction",
        "producer_outcome_mismatch",
    ],
)
async def test_r08_invalid_durable_coordination_fact_fails_closed_before_worker_effect(
    binding_fault: str,
) -> None:
    from tests.control.test_plan001_coordination_decision import LEAD, WRITER
    hub = await load_historical_hub()
    lead = await historical_claim(hub, 0, LEAD)
    if binding_fault == "unknown_member":
        before = await hub.snapshot()
        with pytest.raises(RuntimeError, match="not a declared member"):
            await historical_commit(hub, lead, assignment("worker_z"))
    else:
        await historical_commit(hub, lead, assignment(WRITER))
        session = await hub.service.get_session(hub.session_id)
        interaction = session.durable_interactions[hub.interaction_id]
        message = interaction.messages[0].model_copy(update=(
            {"interaction_id": "interaction-foreign-session"} if binding_fault == "cross_interaction"
            else {"content": assignment("reviewer")}))
        session.durable_interactions[hub.interaction_id] = interaction.model_copy(update={"messages": (message,)})
        await hub.store.put(session)
        before = await hub.snapshot()
        with pytest.raises(RuntimeError):
            await historical_complete(hub, None)
    assert await hub.snapshot() == before
    with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
        await real_child_admit(hub, 1, WRITER)
    assert await hub.snapshot() == before





def _debate_team() -> TeamSpec:
    return TeamSpec(
        id="debate-team",
        members=hub_members("pro", "con"),
        protocol=CollaborationProtocol(mode="debate", topology="broadcast"),
    )


async def test_r09_debate_broadcast_is_omitted_from_capability_surface() -> None:
    """The centralized surface must reject and stop advertising DEBATE/BROADCAST."""

    team = _debate_team()
    rejections: dict[str, str | None] = {}
    for label, call in (
        ("require_executed_team", lambda: require_executed_team(team)),
        ("validate_workflow_blueprint", lambda: validate_workflow_blueprint(blueprint(team))),
    ):
        try:
            call()
        except ValueError as exc:
            rejections[label] = str(exc)
        else:
            rejections[label] = None
    session_admission: str | None = None
    try:
        await SessionService(InMemorySessionStore()).create_session(blueprint(team), orchestration=SessionOrchestration.DECLARED)
    except ValueError as exc:
        session_admission = str(exc)
    advertised_pair = "debate/broadcast" in planner_prompts.PLANNER_SYSTEM
    task_shape = planner_prompts._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]
    assert "team" not in task_shape
    advertised_mode = "debate" in task_shape["execution_mode"].split("|")

    facts = _facts(
        pair=(CollaborationMode.DEBATE.value, CollaborationTopology.BROADCAST.value),
        rejections=rejections,
        session_admission_error=session_admission,
        planner_advertises_pair=advertised_pair,
        planner_advertises_mode=advertised_mode,
    )
    assert all(rejections.values()) and session_admission is not None, facts
    assert not advertised_pair and not advertised_mode, facts


async def test_r09_debate_team_run_produces_zero_child_effects() -> None:
    """No pro/con model effect may occur; the team must be rejected instead.

    WP1 closes this at admission: ``run_fresh_hub`` cannot even open a session
    for a DEBATE team, so the rejection is the observable outcome and there is
    no hub, no durable interaction and no child effect to inspect.
    """

    admission_error: str | None = None
    actors: tuple[str, ...] = ()
    durable_after: dict[str, Any] = durable_summary(None)
    trajectory: tuple[Any, ...] = ()
    try:
        hub, run = await run_fresh_hub(_debate_team())
    except ValueError as exc:
        admission_error = str(exc)
    else:
        actors = run.log.model_actors()
        durable_after = durable_summary(await hub.interaction())
        trajectory = run.log.trajectory()

    facts = _facts(
        child_effects=actors,
        admission_error=admission_error,
        durable_after=durable_after,
        trajectory=trajectory,
    )
    assert actors == (), facts
    assert admission_error is not None and "debate" in admission_error, facts


@pytest.mark.parametrize("topology", ["broadcast", "pipeline"])
async def test_r09_control_static_team_recipes_stay_executable(topology: str) -> None:
    """Positive control: TEAM/BROADCAST and TEAM/PIPELINE keep running."""

    team = TeamSpec(
        id=f"static-{topology}",
        members=hub_members("m1", "m2", "m3"),
        protocol=CollaborationProtocol(mode="team", topology=topology),
    )
    hub, run = await run_fresh_hub(team)
    interaction = await hub.interaction()

    assert run.error is None and run.runtime_error is None
    assert run.log.model_actors() == ("m1", "m2", "m3")
    assert interaction is not None and interaction.status is InteractionStatus.COMPLETED
    assert len(interaction.turns) == len(interaction.messages) == 3
    session = await hub.service.get_session(hub.session_id)
    assert session.status is SessionStatus.COMPLETED




@pytest.mark.parametrize("recipe", HUB_RECIPES)
async def test_r10_every_child_effect_is_admitted_gated_and_committed(recipe: str) -> None:
    run = main_agent([plan(WORKER_A), "actual worker result", conclude_main("first")])
    original = run.provider.complete
    claims = []
    session_id = None
    async def inspect_claim(*args, **kwargs):
        if kwargs.get("role") == WORKER_A:
            current = await run.service.get_session(session_id)
            assert current.durable_interactions == {}
            [actual] = current.nodes["first"].attempts
            assert actual.episode_receipt is None and actual.admitted_outcome is None
            assert actual.node_spec_snapshot is not None and actual.request_digest
            claims.append((actual.node_spec_snapshot.role, actual.status, actual.lease_token, actual.id))
        return await original(*args, **kwargs)
    run.provider.complete = inspect_claim
    session = await run.agent.start_goal(GoalSpec(objective="Every worker effect needs an admitted claim"))
    session_id = session.id
    await run.agent.run_session(session.id)
    stored = await run.service.get_session(session.id)
    assert model_roles(run) == ("planner", WORKER_A, "planner")
    assert len(claims) == 1 and claims[0][0] == WORKER_A
    assert claims[0][1] is AttemptStatus.RUNNING and claims[0][2] and claims[0][3]
    assert stored.durable_interactions == {}
    [actual] = stored.nodes["first"].attempts
    assert actual.status is AttemptStatus.SUCCEEDED and actual.lease_token is None
    assert actual.committed_gate_result is not None and actual.admitted_outcome is not None
    assert actual.admitted_outcome_digest == actual.admitted_outcome.canonical_digest()
    assert actual.id == claims[0][3]
    assert actual.episode_receipt.capture_lease_token == claims[0][2]
    assert actual.episode_receipt.trace.execution_id == actual.id
    assert actual.admitted_outcome.source_receipt_digest == actual.episode_receipt_digest
    assert [fact.kind.value for fact in stored.decisions] == ["plan", "complete"]
    assert stored.nodes["first"].latest_attempt().committed_gate_result is not None





def _planner_payload(missing: str) -> dict[str, Any]:
    task: dict[str, Any] = {
        "key": "work",
        "role": "researcher",
        "description": "Do the work.",
        "execution_mode": "direct",
    }
    if missing == "role":
        del task["role"]
    elif missing == "execution_mode":
        del task["execution_mode"]
    elif missing == "protocol":
        task["execution_mode"] = "team"
        task["team"] = {
            "id": "planned-team",
            "members": [{"id": "lead", "role": "lead"}, {"id": "helper", "role": "helper"}],
        }
    return {"name": "plan", "rationale": "model", "tasks": [task]}


@pytest.mark.parametrize("missing", ["role", "execution_mode", "protocol"])
async def test_r11a_planner_payload_without_semantics_does_not_project(missing: str) -> None:
    """Owner matrix: typed projection parses; it must not supply semantics."""

    provider = MockProvider(scripted=[ScriptedTurn(content=json.dumps(_planner_payload(missing)))])
    planner = ModelGoalPlanner(provider)
    projected: dict[str, Any] | None = None
    error: str | None = None
    try:
        plan = await planner.initial_plan(GoalSpec(objective="plan without semantics"))
    except PlannerOutputError as exc:
        error = str(exc)
    else:
        task = plan.tasks[0]
        projected = {
            "role": task.role,
            "execution_mode": task.execution_mode.value,
            "protocol": (
                None if task.team is None else task.team.protocol.model_dump(mode="json")
            ),
        }

    assert error is not None and projected is None, _facts(
        missing=missing, projected_defaults=projected
    )


def _vote_team(*voters: str) -> TeamSpec:
    return TeamSpec(
        id="vote-team",
        members=hub_members(*voters),
        protocol=CollaborationProtocol(
            mode="vote",
            topology="broadcast",
            aggregation="vote",
            arbitration="majority",
        ),
    )


async def test_r11b_vote_team_is_rejected_at_admission_with_zero_effects() -> None:
    """No ballot may be cast and no winner manufactured: the team is rejected instead.

    Successor of "vote without declared options reports no winner on the wire":
    there is no vote wire any more, so the observable outcome is the admission
    rejection — no hub, no durable interaction, no child effect to inspect.
    """

    admission_error: str | None = None
    actors: tuple[str, ...] = ()
    durable_after: dict[str, Any] = durable_summary(None)
    trajectory: tuple[Any, ...] = ()
    try:
        hub, run = await run_fresh_hub(
            _vote_team("v1", "v2", "v3"),
            script={"v1": ["ship it"], "v2": ["Ship it!"], "v3": ["hold"]},
        )
    except ValueError as exc:
        admission_error = str(exc)
    else:
        actors = run.log.model_actors()
        durable_after = durable_summary(await hub.interaction())
        trajectory = run.log.trajectory()

    facts = _facts(
        child_effects=actors,
        admission_error=admission_error,
        durable_after=durable_after,
        trajectory=trajectory,
    )
    assert actors == (), facts
    assert admission_error is not None, facts
    assert "mode='vote' is not executed" in admission_error, facts
    assert "aggregation='vote' is not executed" in admission_error, facts
    assert "arbitration='majority' is not executed" in admission_error, facts


async def test_r11c_vote_is_omitted_from_capability_surface() -> None:
    """Successor of "tie rejection marks the interaction FAILED": no tie can arise.

    The recipe is rejected by ``require_executed_team``, workflow validation and
    session admission alike, and the planner no longer advertises the mode, the
    aggregation or the arbitration.
    """

    team = _vote_team("v1", "v2")
    rejections: dict[str, str | None] = {}
    for label, call in (
        ("require_executed_team", lambda: require_executed_team(team)),
        ("validate_workflow_blueprint", lambda: validate_workflow_blueprint(blueprint(team))),
    ):
        try:
            call()
        except ValueError as exc:
            rejections[label] = str(exc)
        else:
            rejections[label] = None
    session_admission: str | None = None
    try:
        await SessionService(InMemorySessionStore()).create_session(blueprint(team), orchestration=SessionOrchestration.DECLARED)
    except ValueError as exc:
        session_admission = str(exc)
    shape = planner_prompts._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]
    assert "team" not in shape
    advertised = {
        "pair": "vote/broadcast" in planner_prompts.PLANNER_SYSTEM,
        "mode": "vote" in shape["execution_mode"].split("|"),
        "aggregation": "aggregation" in shape,
        "arbitration": "arbitration" in shape,
        "prose": "vote" in planner_prompts.PLANNER_SYSTEM,
    }

    facts = _facts(
        pair=(CollaborationMode.VOTE.value, CollaborationTopology.BROADCAST.value),
        rejections=rejections,
        session_admission_error=session_admission,
        planner_advertises=advertised,
    )
    assert all(rejections.values()) and session_admission is not None, facts
    assert all("vote" in error for error in rejections.values() if error), facts
    assert not any(advertised.values()), facts
