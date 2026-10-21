"""PLAN-20260809-001 WP0R executable RED: Agent-driven centralized coordination.

Every case drives the REAL production entry
``OrchestratorAgent.run_session -> ExecutionHarness -> AgentNodeInvoker ->
NativeTeamExecutor -> Control child admission -> child ExecutionHarness ->
GateResult -> Control commit`` over a hub team whose roster is ``[A, B]`` and
whose hub is the session orchestrator itself
(``tests/orchestration/plan001_wp0r_support.py``). The orchestrator's team-turn
output is scripted (an assignment naming one worker, a conclude, or a
malformed decision) and the assertions are about CAUSAL outcomes only: which
actors produced model effects, in what order, what each worker saw, what
Control accepted, and what a fresh resume executed.

RED cases are ``xfail(strict=True)``: on ``main@ad3b56e`` the module is green
under plain pytest and every RED FAILS under ``--runxfail``. Positive controls
and the R-10 S4 sentinel are plain tests and must stay green. Each xfail reason
names what the base does instead, with the production line it hits.

PLAN-001 WP2a (Control coordination fact + decision-driven loop) turned R-01,
R-02, R-03, R-04, R-05 and R-08 green with their assertions unchanged. Two of
them (R-05's completion half, R-08[unknown_member]) needed a PREMISE migration:
their WP0R setup killed a worker the coordinator never selected, which the
decision-driven loop makes unreachable; each now sets up the scenario the
semantic actually describes and asserts the same facts ("premise migration,
assertions preserved", ledgered in ``CHK-P001-WP2A-FACT-evidence.md``).
The base-behaviour positive controls and the R-10 script were updated to the
coordinator-first trajectory.

PLAN-001 WP2b turned R-06 and R-07 x2 green: worker visibility is now the
coordinator's relay (its ``assign`` + ``context_refs`` originals), the worker's
return edge is ``DurableMessage.in_reply_to``, and a fresh resume executes the
exact pending operation read from the recorded decisions. Under D1-a the
``delegation/coordinator`` label left the executed envelope, so every case that
was built on it now runs on ``team/coordinator`` (the second hub recipe is the
same recipe with ``collect`` aggregation); R-07(a)/(b) additionally moved onto
the reachable crash windows (kill the ASSIGNED worker; kill the parent at the
coordinator's second admission) — "premise migration, assertions preserved",
ledgered in ``CHK-P001-WP2B-OWNERSHIP-evidence.md``. The module carries no
``xfail`` any more.

PLAN-001 WP4b (ADR-0013) lifted the hub: the ``coordinator`` member is gone and
every assign/conclude is produced by the ORCHESTRATOR's own episode for the
node (actor ``ORCHESTRATOR``, the node's role). Every R-01..R-11 assertion keeps
its semantics ("hub said B, only B ran", "no decision -> zero sub-agent
effects", "conclude -> completion without all members", "resume runs exactly
the assigned sub-agent"); only the premise changed: the hub's scripted lines are
keyed by ``ORCHESTRATOR`` and the roster no longer contains the hub. The
``team/coordinator/collect`` recipe left the envelope (autonomous orchestration
always concludes with ``coordinator_summary``), so its parametrizations are
gone and R-05's completion half replays the typed outcome the executor
committed — ledgered in ``CHK-P001-WP4B-HUB-evidence.md``.

PLAN-001 WP4c (2026-09-27) removed VOTE from the executed envelope. R-11(b)
("the wire must not manufacture a winner from prose") and R-11(c) ("a rejected
tie is a FAILED interaction") described the vote pipeline; with no vote pipeline
their semantic collapses into the capability-honesty shape of R-09: a VOTE team
is rejected at admission with zero child effects and is not advertised. The
vote positive control is gone with the recipe — ledgered in
``CHK-P001-WP4C-VOTE-evidence.md``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.control import (
    InMemorySessionStore,
    SessionService,
    SessionStatus,
)
from hydramind.control.interaction_state import InteractionStatus, TurnStatus, durable_message_id
from hydramind.control.states import NodeStatus, SessionOrchestration
from hydramind.control.workflow_contract import validate_workflow_blueprint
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
from tests.orchestration.plan001_wp0r_support import (
    HUB_RECIPES,
    ORCHESTRATOR,
    TEAM_AUTONOMOUS,
    WORKER_A,
    WORKER_B,
    WORKERS,
    assignment,
    blueprint,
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


def _facts(**facts: Any) -> dict[str, Any]:
    """Assertion payload: the Agent decision next to the observed trajectory."""

    return facts


# =============================================================================
# Positive controls: the base trajectory the RED cases correct
# =============================================================================


@pytest.mark.parametrize("recipe", HUB_RECIPES)
async def test_control_base_trajectory_follows_the_coordinator_decisions(recipe: str) -> None:
    """Positive control for R-01..R-05 (WP2a): the orchestrator's decisions fix the order.

    Replaces the base control ``…follows_declared_member_order`` (which pinned
    the strategy-fixed trajectory the RED cases correct): ``assignment(B) -> B
    -> conclude`` is the whole interaction and the declared roster order (A, B)
    plays no part.
    """

    hub, run = await run_fresh_hub(
        hub_team(recipe), script={ORCHESTRATOR: [assignment(WORKER_B), conclude()]}
    )
    interaction = await hub.interaction()
    expected_order = (ORCHESTRATOR, WORKER_B, ORCHESTRATOR)

    assert run.error is None and run.runtime_error is None
    assert run.log.model_actors() == expected_order, _facts(trajectory=run.log.trajectory())
    assert interaction is not None and interaction.status is InteractionStatus.COMPLETED
    assert tuple(turn.agent_id for turn in interaction.turns) == expected_order
    assert [(fact.kind, fact.target_agent_id) for fact in interaction.decisions] == [
        ("assign", WORKER_B),
        ("conclude", None),
    ]
    session = await hub.service.get_session(hub.session_id)
    assert session.status is SessionStatus.COMPLETED


# =============================================================================
# R-01 Coordinator-first
# =============================================================================


# GREEN since PLAN-001 WP2a: no decision recorded -> only the orchestrator is admitted.
async def test_r01_first_child_effect_is_the_coordinator() -> None:
    """Owner matrix: Orchestration must not usurp the orchestrator's first move."""

    hub, run = await run_fresh_hub(hub_team(TEAM_AUTONOMOUS))
    actors = run.log.model_actors()

    assert actors[:1] == (ORCHESTRATOR,), _facts(
        hub_actor=ORCHESTRATOR,
        orchestration=hub.team.protocol.orchestration,
        declared_members=tuple(member.id for member in hub.team.members),
        first_effect=actors[:1],
        trajectory=run.log.trajectory(),
    )


# =============================================================================
# R-02 Target causality
# =============================================================================


@pytest.mark.parametrize("recipe", HUB_RECIPES)
@pytest.mark.parametrize("target", WORKERS)
# GREEN since PLAN-001 WP2a: the recorded assign admits exactly its target.
async def test_r02_assignment_target_selects_the_only_worker(recipe: str, target: str) -> None:
    """Owner matrix: Kernel scheduling usurps the Coordinator's target choice."""

    _hub, run = await run_fresh_hub(hub_team(recipe), script={ORCHESTRATOR: [assignment(target)]})
    coordinator_said = run.log.model_effects(ORCHESTRATOR)[0].content
    worker_effects = run.log.worker_model_actors()

    assert worker_effects == (target,), _facts(
        recipe=recipe,
        coordinator_said=coordinator_said,
        worker_effects=worker_effects,
        trajectory=run.log.trajectory(),
    )


# =============================================================================
# R-03 Missing / invalid decision
# =============================================================================


@pytest.mark.parametrize(
    ("kind", "coordinator_output"),
    [
        ("empty", ""),
        ("malformed", "please have someone look at this (not a decision)"),
        ("unknown_member", assignment("worker_z")),
    ],
)
# GREEN since PLAN-001 WP2a: Control rejects the coordinator commit with zero writes.
async def test_r03_missing_or_invalid_decision_yields_zero_worker_effects(
    kind: str, coordinator_output: str
) -> None:
    """Owner matrix: typed projection/fallback must not invent an actor."""

    hub, run = await run_fresh_hub(
        hub_team(TEAM_AUTONOMOUS), script={ORCHESTRATOR: [coordinator_output]}
    )
    interaction = await hub.interaction()
    worker_effects = run.log.worker_model_actors()
    durable = durable_summary(interaction)

    assert worker_effects == () and len(durable["turns"]) == 1, _facts(
        decision_kind=kind,
        coordinator_said=coordinator_output,
        worker_effects=worker_effects,
        durable_after=durable,
        trajectory=run.log.trajectory(),
    )


# =============================================================================
# R-04 Subset + return
# =============================================================================


# GREEN since PLAN-001 WP2a: a consumed assign returns control to the coordinator,
# which reads the committed return; the unselected worker never runs.
async def test_r04_subset_selection_returns_to_coordinator() -> None:
    """Expected effect trajectory: C -> A -> C, with B silent."""

    _hub, run = await run_fresh_hub(
        hub_team(TEAM_AUTONOMOUS),
        script={ORCHESTRATOR: [assignment(WORKER_A), conclude("worker_a result accepted")]},
    )
    actors = run.log.model_actors()
    a_output = default_output(WORKER_A)
    # WP4d R8: the hub reads A's return under its id header, so match by content.
    seen_a_output = tuple(
        actor
        for actor in (ORCHESTRATOR, WORKER_B)
        for episode in run.log.peer_contents_seen_by(actor)
        if any(a_output in content for content in episode)
    )

    facts = _facts(
        coordinator_said=run.log.model_effects(ORCHESTRATOR)[0].content,
        effect_trajectory=actors,
        worker_b_effects=len(run.log.model_effects(WORKER_B)),
        who_saw_worker_a_output=seen_a_output,
        trajectory=run.log.trajectory(),
    )
    assert actors == (ORCHESTRATOR, WORKER_A, ORCHESTRATOR), facts
    assert seen_a_output == (ORCHESTRATOR,), facts


# =============================================================================
# R-05 Conclude
# =============================================================================


# GREEN since PLAN-001 WP2a — premise migration, assertions preserved. WP0R's
# completion half killed worker_a inside its episode after the conclude (the
# base loop admitted it next); the decision-driven loop never reaches a worker
# after a conclude, so that premise is unreachable. The half now observes the
# run in which the orchestrator concluded first and replays the SAME Control
# commit the executor calls (collaboration_team.py, commit_interaction_result)
# over that interaction, where only the orchestrator ever acted. WP4b: the
# collect-aggregation hub left the envelope, so the replay carries the typed
# outcome the executor committed (the conclude's summary) — same commit, same
# idempotency assertion.
async def test_r05_first_round_conclude_completes_without_worker_effects() -> None:
    """Owner matrix: Control must not derive business completion from membership."""

    # Trajectory half: the orchestrator concludes on its first output.
    hub, run = await run_fresh_hub(hub_team(TEAM_AUTONOMOUS), script={ORCHESTRATOR: [conclude()]})
    worker_effects = run.log.worker_model_actors()

    # Completion half: the same Control commit the executor calls over an
    # interaction where only the orchestrator has acted. The executor already
    # committed it inside the run; calling it again is the idempotent replay
    # and must neither raise nor change the durable aggregate.
    committed = await hub.interaction()
    assert committed is not None and committed.outcome is not None
    before = durable_summary(committed)
    completion_error: str | None = None
    try:
        await hub.control.commit_interaction_result(
            hub.session_id,
            interaction_id=hub.interaction_id,
            execution_id=await hub.parent_execution_id(),
            coordinator=committed.outcome.coordinator,
        )
    except RuntimeError as exc:
        completion_error = str(exc)
    after = durable_summary(await hub.interaction())

    facts = _facts(
        coordinator_said=conclude(),
        worker_effects_after_conclude=worker_effects,
        control_completion_error=completion_error,
        durable_before_completion=before,
        durable_after_completion=after,
        trajectory=run.log.trajectory(),
    )
    assert worker_effects == (), facts
    assert completion_error is None and after["status"] == "completed", facts
    # Only the orchestrator's turn exists: completion came from its conclude,
    # not from a membership count (the two roster sub-agents never acted).
    assert tuple(agent for _index, agent, _status in after["turns"]) == (ORCHESTRATOR,), facts
    assert after == before, facts


# =============================================================================
# R-06 Visibility
# =============================================================================


# GREEN since PLAN-001 WP2b: a worker's seed is the coordinator's relay only —
# its assign plus any context_refs originals. Migrated from the retired
# delegation/coordinator label to team/coordinator (D1-a); assertion unchanged,
# strengthened with the exact seed.
async def test_r06_delegate_does_not_read_peer_worker_output() -> None:
    """Workers see the task and the coordinator's words, never a peer's result.

    Fixture (re-armed after WP2a): the coordinator assigns A, reads A's return,
    then assigns B; B's seed must not carry A's output. The assertion is the
    WP0R one, unchanged.
    """

    _hub, run = await run_fresh_hub(
        hub_team(TEAM_AUTONOMOUS),
        script={ORCHESTRATOR: [assignment(WORKER_A), assignment(WORKER_B), conclude()]},
    )
    assert run.log.model_actors() == (ORCHESTRATOR, WORKER_A, ORCHESTRATOR, WORKER_B, ORCHESTRATOR)
    b_saw_senders = run.log.peer_senders_seen_by(WORKER_B)
    peer_outputs_seen_by_b = tuple(
        sender for episode in b_saw_senders for sender in episode if sender in WORKERS
    )

    facts = _facts(
        coordinator_said=run.log.model_effects(ORCHESTRATOR)[0].content,
        worker_b_seed_senders=b_saw_senders,
        worker_b_seed_contents=run.log.peer_contents_seen_by(WORKER_B),
        trajectory=run.log.trajectory(),
    )
    assert peer_outputs_seen_by_b == (), facts
    # WP2b: the seed is exactly the coordinator's assign that admitted B; A's
    # return would reach B only through an explicit context_ref (none here).
    assert b_saw_senders == ((ORCHESTRATOR,),), facts
    assert [
        json.loads(content) for episode in run.log.peer_contents_seen_by(WORKER_B) for content in episode
    ] == [json.loads(assignment(WORKER_B))], facts
    # WP4d R5: the FULL seed — every role — is the relay alone; the parent node
    # prompt (task, upstream outputs, memory) never reaches a sub-agent.
    assert [
        [(role, sender, json.loads(content)) for role, sender, content in episode]
        for episode in run.log.messages_seen_by(WORKER_B)
    ] == [[("assistant", ORCHESTRATOR, json.loads(assignment(WORKER_B)))]], facts


async def test_r06_control_hub_workers_see_no_peer_output() -> None:
    """Positive control: under TEAM/ORCHESTRATOR workers are already isolated.

    WP2a: the coordinator must now assign each worker in turn (A, then B) and
    conclude; the hub-only channel means the coordinator's final episode reads
    both worker returns while neither worker read a peer.
    """

    _hub, run = await run_fresh_hub(
        hub_team(TEAM_AUTONOMOUS),
        script={ORCHESTRATOR: [assignment(WORKER_A), assignment(WORKER_B), conclude()]},
    )

    assert run.log.model_actors() == (ORCHESTRATOR, WORKER_A, ORCHESTRATOR, WORKER_B, ORCHESTRATOR)
    # WP2b: each worker reads its own assign from the coordinator and nothing else.
    assert run.log.peer_senders_seen_by(WORKER_A) == ((ORCHESTRATOR,),)
    assert run.log.peer_senders_seen_by(WORKER_B) == ((ORCHESTRATOR,),)
    # The hub itself reads every worker result (hub-only channel).
    assert run.log.peer_senders_seen_by(ORCHESTRATOR)[-1] == (
        ORCHESTRATOR, WORKER_A, ORCHESTRATOR, WORKER_B,
    )
    # WP4d R5: the complete seed set per actor — a worker starts from exactly
    # its assign (sender AND content, no other role); the hub also starts from
    # the node task, which never reaches a worker.
    for worker in WORKERS:
        assert [
            [(role, sender, json.loads(content)) for role, sender, content in episode]
            for episode in run.log.messages_seen_by(worker)
        ] == [[("assistant", ORCHESTRATOR, json.loads(assignment(worker)))]]
    hub_task = [
        (role, content)
        for role, _sender, content in run.log.messages_seen_by(ORCHESTRATOR)[0]
        if role != "assistant"
    ]
    assert hub_task and all(role == "user" for role, _ in hub_task)
    assert all(
        [(role, content) for role, _s, content in episode if role != "assistant"] == hub_task
        for episode in run.log.messages_seen_by(ORCHESTRATOR)
    )


# =============================================================================
# R-07 Resume exact operation
# =============================================================================


# GREEN since PLAN-001 WP2b — premise migration, assertions preserved. WP0R
# killed worker_a inside its episode after assignment(worker_b) because the base
# loop admitted worker_a next; the decision-driven loop never admits it. The
# crash now hits the ASSIGNED worker (worker_b) inside its admitted episode —
# the durable state at the crash is exactly the WP0R premise ("after the
# assignment(B) commit, B pending") — and the label moved to team/coordinator.
async def test_r07_resume_after_assignment_commit_executes_only_the_assigned_worker() -> None:
    """Crash after the coordinator's assignment(B) commit; resume must run B."""

    hub = await open_hub_session(hub_team(TEAM_AUTONOMOUS))
    first = await run_attempt(
        hub,
        script={ORCHESTRATOR: [assignment(WORKER_B)]},
        crash_actors={WORKER_B},
        owner="attempt-1",
    )
    assert first.error is not None
    crashed = durable_summary(await hub.interaction())
    await hub.recover_after_crash()

    resumed = await run_attempt(hub, script={ORCHESTRATOR: [conclude()]}, owner="attempt-2")
    resumed_actors = resumed.log.model_actors()

    facts = _facts(
        coordinator_said=first.log.model_effects(ORCHESTRATOR)[0].content,
        durable_at_crash=crashed,
        resumed_effects=resumed_actors,
        durable_after_resume=durable_summary(await hub.interaction()),
        resumed_trajectory=resumed.log.trajectory(),
    )
    assert resumed_actors[:1] == (WORKER_B,), facts
    assert ORCHESTRATOR not in resumed_actors[:1], facts
    # The durable state at the crash is the premise: assignment(B) committed,
    # B's turn pending, nothing else. The resume ran B, then the coordinator.
    assert crashed["turns"] == ((0, ORCHESTRATOR, "completed"), (1, WORKER_B, "pending")), facts
    assert crashed["decisions"] == ((0, "assign", WORKER_B),), facts
    assert resumed_actors == (WORKER_B, ORCHESTRATOR), facts


# GREEN since PLAN-001 WP2b — premise migration, assertions preserved. WP0R
# killed worker_b inside its episode after assignment(worker_a) because the base
# loop admitted it next; the decision-driven loop never admits worker_b. The
# crash now kills the PARENT at the coordinator's second admission (after A's
# commit) — the durable state at the crash is exactly the WP0R premise ("after
# the assigned worker's commit") — and the label moved to team/coordinator.
async def test_r07_resume_after_worker_commit_returns_to_coordinator() -> None:
    """Crash after the assigned worker's commit; resume must return to C."""

    hub = await open_hub_session(hub_team(TEAM_AUTONOMOUS))
    first = await run_attempt(
        hub,
        script={ORCHESTRATOR: [assignment(WORKER_A)]},
        crash_before_admission_at={(ORCHESTRATOR, 2)},
        owner="attempt-1",
    )
    assert first.error is not None
    crashed = durable_summary(await hub.interaction())
    await hub.recover_after_crash()

    resumed = await run_attempt(hub, script={ORCHESTRATOR: [conclude()]}, owner="attempt-2")
    resumed_actors = resumed.log.model_actors()

    facts = _facts(
        coordinator_said=first.log.model_effects(ORCHESTRATOR)[0].content,
        first_attempt_effects=first.log.model_actors(),
        durable_at_crash=crashed,
        resumed_effects=resumed_actors,
        durable_after_resume=durable_summary(await hub.interaction()),
        resumed_trajectory=resumed.log.trajectory(),
    )
    assert resumed_actors[:1] == (ORCHESTRATOR,), facts
    # Premise: A's return was committed (in_reply_to the assign) before the
    # crash; the resume neither re-ran A nor replayed the assignment turn.
    assert first.log.model_actors() == (ORCHESTRATOR, WORKER_A), facts
    assert crashed["turns"] == ((0, ORCHESTRATOR, "completed"), (1, WORKER_A, "completed")), facts
    assert crashed["messages"][1][3] == durable_message_id(hub.interaction_id, 0, ORCHESTRATOR), facts
    assert resumed_actors == (ORCHESTRATOR,), facts


async def test_control_resume_reuses_committed_coordinator_turn_without_replay() -> None:
    """Positive control for R-07: committed turns are never re-run on resume.

    WP2a: the killed worker is the ASSIGNED one (worker_b), since no other
    worker is ever admitted; the fresh attempt re-runs only worker_b's pending
    turn and then the coordinator's next (conclude) turn. The coordinator's
    committed assignment turn is reused, never re-executed.
    """

    hub = await open_hub_session(hub_team(TEAM_AUTONOMOUS))
    first = await run_attempt(
        hub,
        script={ORCHESTRATOR: [assignment(WORKER_B)]},
        crash_actors={WORKER_B},
        owner="attempt-1",
    )
    assert first.error is not None
    await hub.recover_after_crash()
    resumed = await run_attempt(hub, script={ORCHESTRATOR: [conclude()]}, owner="attempt-2")
    interaction = await hub.interaction()

    assert resumed.error is None and resumed.runtime_error is None
    assert resumed.log.model_actors() == (WORKER_B, ORCHESTRATOR), _facts(
        resumed_trajectory=resumed.log.trajectory()
    )
    assert len(first.log.model_effects(ORCHESTRATOR)) == 1
    assert [record.content for record in resumed.log.model_effects(ORCHESTRATOR)] == [conclude()]
    assert interaction is not None
    assert interaction.status is InteractionStatus.COMPLETED
    assert interaction.recovered_from_turn_index == 1
    assert [message.sender for message in interaction.messages] == [
        ORCHESTRATOR, WORKER_B, ORCHESTRATOR,
    ]
    assert [(fact.kind, fact.target_agent_id) for fact in interaction.decisions] == [
        ("assign", WORKER_B),
        ("conclude", None),
    ]


# =============================================================================
# R-08 Invalid durable binding
# =============================================================================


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
    """Missing/stale/foreign/mismatched binding must be rejected pre-effect."""

    hub = await open_hub_session(hub_team(TEAM_AUTONOMOUS))
    if binding_fault == "unknown_member":
        # assignment(worker_z) is rejected at the coordinator's own commit: no
        # decision, no message and no committed turn are ever written, and no
        # worker is admitted, so there is nothing for a resume to re-bind.
        first = await run_attempt(
            hub, script={ORCHESTRATOR: [assignment("worker_z")]}, owner="attempt-1"
        )
        interaction = await hub.interaction()
        durable_before = durable_summary(interaction)
        # The refusal is a raised error, not a FAIL decision (ADR-0015 D6):
        # Control aborts the attempt and requeues the node.
        assert first.error is None and first.decision is None
        assert "not a declared member" in str(first.runtime_error), durable_before
        assert await hub.node_status() is NodeStatus.QUEUED
        assert interaction is not None and interaction.decisions == ()
        assert durable_before["messages"] == ()
        # The only durable turn is the coordinator's admitted (uncommitted) claim.
        assert durable_before["turns"] == ((0, ORCHESTRATOR, "pending"),)
        observed, worker_effects = first, first.log.worker_model_actors()
    else:
        # The parent dies right after the coordinator's commit and BEFORE any
        # worker is claimed, so the fresh attempt's first worker admission is
        # the first place the durable coordination fact can be checked.
        first = await run_attempt(
            hub,
            script={ORCHESTRATOR: [assignment(WORKER_A)]},
            crash_before_admission={WORKER_A},
            owner="attempt-1",
        )
        assert first.error is not None
        assert first.log.worker_model_actors() == ()
        await hub.recover_after_crash()
        if binding_fault == "cross_interaction":
            await _tamper_coordinator_message(hub, interaction_id="interaction-foreign-session")
        else:
            await _tamper_coordinator_message(hub, content=assignment(WORKER_B))
        durable_before = durable_summary(await hub.interaction())
        observed = await run_attempt(hub, owner="attempt-2")
        worker_effects = observed.log.worker_model_actors()
    decision = observed.decision

    assert worker_effects == (), _facts(
        binding_fault=binding_fault,
        durable_fact_presented=durable_before,
        resumed_worker_effects=worker_effects,
        resume_outcome=(
            None if decision is None else (decision.kind.value, decision.error)
        ),
        durable_after_resume=durable_summary(await hub.interaction()),
        resumed_trajectory=observed.log.trajectory(),
    )


# =============================================================================
# R-09 Capability honesty
# =============================================================================


def _debate_team() -> TeamSpec:
    return TeamSpec(
        id="debate-team",
        members=hub_members("pro", "con"),
        protocol=CollaborationProtocol(mode="debate", topology="broadcast"),
    )


# GREEN since PLAN-001 WP1 group D: DEBATE left EXECUTED_MODES / the pair set.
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
    advertised_mode = "debate" in (
        planner_prompts._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]["team"]["protocol"]["mode"]
    )

    facts = _facts(
        pair=(CollaborationMode.DEBATE.value, CollaborationTopology.BROADCAST.value),
        rejections=rejections,
        session_admission_error=session_admission,
        planner_advertises_pair=advertised_pair,
        planner_advertises_mode=advertised_mode,
    )
    assert all(rejections.values()) and session_admission is not None, facts
    assert not advertised_pair and not advertised_mode, facts


# GREEN since PLAN-001 WP1 group D: DebateStrategy is gone; admission rejects DEBATE.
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


# =============================================================================
# R-10 S4 sentinel (must stay GREEN)
# =============================================================================


@pytest.mark.parametrize("recipe", HUB_RECIPES)
async def test_r10_every_child_effect_is_admitted_gated_and_committed(recipe: str) -> None:
    """Coordinator and workers alike: admission -> child Harness -> Gate -> commit.

    WP2a: the three gated effects are C(assign A) -> A -> C(conclude); the
    interaction can only complete on the coordinator's conclude, and the
    durable summary is that conclude's summary (contract §2 WP2a completion).
    """

    hub, run = await run_fresh_hub(
        hub_team(recipe),
        script={ORCHESTRATOR: [assignment(WORKER_A), conclude("hub verdict")]},
    )
    records = run.log.records
    interaction = await hub.interaction()

    assert run.error is None and run.runtime_error is None
    model_effects = [index for index, record in enumerate(records) if record.kind == "model"]
    assert len(model_effects) == 3
    for position in model_effects:
        effect = records[position]
        preceding = [
            record
            for record in records[:position]
            if record.kind in {"admit", "child_episode"} and record.actor == effect.actor
        ]
        admissions = [record for record in preceding if record.kind == "admit"]
        episodes = [record for record in preceding if record.kind == "child_episode"]
        # Control admitted this actor/turn (pending + leased) BEFORE its effect ...
        assert admissions, _facts(effect=effect.actor, trajectory=run.log.trajectory())
        assert admissions[-1].claim == {"status": "pending", "leased": True}
        # ... the effect ran inside the recursive child Harness for the same turn ...
        assert episodes and episodes[-1].turn_index == admissions[-1].turn_index
        # ... and the durable claim was still live at the moment of the model effect.
        assert effect.claim["turn_index"] == admissions[-1].turn_index
        assert effect.claim["status"] == "pending" and effect.claim["leased"] is True

    assert interaction is not None
    assert interaction.status is InteractionStatus.COMPLETED
    assert len(interaction.turns) == len(interaction.messages) == 3
    for turn in interaction.turns:
        assert turn.status is TurnStatus.COMPLETED
        assert turn.committed_gate_result is not None
        assert turn.admitted_outcome is not None
        assert turn.admitted_outcome_digest == turn.admitted_outcome.canonical_digest()
        assert turn.turn_lease_token is None
    assert [turn.agent_id for turn in interaction.turns] == [ORCHESTRATOR, WORKER_A, ORCHESTRATOR]
    # WP2b return edge: the worker's message answers the assign; the hub's answer nothing.
    assert [message.in_reply_to for message in interaction.messages] == [
        None, durable_message_id(hub.interaction_id, 0, ORCHESTRATOR), None,
    ]
    # The coordinator's decisions are Control facts bound to their producer turns.
    assert [
        (fact.producer_turn_index, fact.kind, fact.target_agent_id) for fact in interaction.decisions
    ] == [(0, "assign", WORKER_A), (2, "conclude", None)]
    for fact in interaction.decisions:
        producer = interaction.turn_by_index(fact.producer_turn_index)
        assert producer is not None
        assert fact.producer_outcome_digest == producer.admitted_outcome_digest
    # The child report builder (agent_invocation.py) parses JSON-shaped content
    # into report.output, so the committed coordinator message is a compact
    # re-serialization of what it said; the typed projection reads that content.
    assert json.loads(interaction.messages[0].content) == json.loads(assignment(WORKER_A))
    assert interaction.outcome is not None and interaction.outcome.coordinator is not None
    assert interaction.outcome.coordinator.summary == "hub verdict"


# =============================================================================
# R-11 Vote / planner honesty
# =============================================================================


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
# GREEN since PLAN-001 WP1 group A: planner ingestion fails closed on missing semantics.
async def test_r11a_planner_payload_without_semantics_does_not_project(missing: str) -> None:
    """Owner matrix: typed projection parses; it must not supply semantics."""

    provider = MockProvider(scripted=[ScriptedTurn(content=json.dumps(_planner_payload(missing)))])
    planner = ModelGoalPlanner(provider, max_json_repairs=0)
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


# GREEN since PLAN-001 WP4c: VOTE left EXECUTED_MODES / aggregations / arbitrations.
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


# GREEN since PLAN-001 WP4c: the capability surface names and rejects VOTE / MAJORITY.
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
    shape = planner_prompts._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]["team"]["protocol"]
    advertised = {
        "pair": "vote/broadcast" in planner_prompts.PLANNER_SYSTEM,
        "mode": "vote" in shape["mode"].split("|"),
        "aggregation": "vote" in shape["aggregation"].split("|"),
        "arbitration": "majority" in shape["arbitration"].split("|"),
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
