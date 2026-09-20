"""PLAN-002 protected aggregate provenance from real gated child facts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    ExecutionLeaseMode,
    InMemorySessionStore,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import GateRegistry
from hydramind.kernel.contracts import MessageRole
from hydramind.mas import (
    AgentSpec,
    ArbitrationStrategy,
    CollaborationProtocol,
    CoordinatorOutcome,
    TeamSpec,
    build_vote_outcome,
    member_vote_record,
)
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.coordination_projection import (
    project_coordination_decision_from_outcome,
)
from hydramind.testing import MockProvider, ScriptedTurn
from tests.control.test_child_execution_commit import (
    HARNESS_ID,
    NODE_KEY,
    _admission_kwargs,
    _outcome,
)
from tests.orchestration.plan001_wp0r_support import assignment, conclude

# PLAN-20260809-001 WP2a: a COORDINATOR interaction is coordinator-driven. The
# gated coordinator fixture is now lead(assign writer) -> writer -> lead(conclude)
# and the protected summary is the conclude's summary, recomputed by Control.
COORDINATOR_CONTENTS = (assignment("writer"), "worker evidence", conclude("Agent summary"))


def gate_fn() -> Any:
    return GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()


def team_for(mode: str) -> TeamSpec:
    protocol = (
        CollaborationProtocol(
            mode="vote",
            topology="broadcast",
            aggregation="vote",
            arbitration="majority",
            vote_options=("yes", "no"),
        )
        if mode == "vote"
        else CollaborationProtocol(
            topology="coordinator", aggregation="coordinator_summary", coordinator_id="lead"
        )
    )
    return TeamSpec(
        id="team-a",
        members=(AgentSpec(id="writer", role="writer"), AgentSpec(id="lead", role="coordinator")),
        protocol=protocol,
    )


async def gated_team(
    mode: str,
    store: Any = None,
    *,
    team: TeamSpec | None = None,
    contents: tuple[str, str] | None = None,
) -> tuple[Any, ...]:
    store = store or InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(service, gate_fn=gate_fn())
    team = team or team_for(mode)
    adaptive = team.protocol.topology.value == "coordinator"
    if mode == "subagent":
        members: tuple[str, ...] = ("writer",)
    elif adaptive:
        members = ("lead", "writer", "lead")
    else:
        members = ("writer", "lead")
    contents = contents or (
        ("yes", "yes")
        if mode == "vote"
        else COORDINATOR_CONTENTS
        if adaptive
        else ("worker evidence", "Agent summary")
    )
    roles = {member.id: member.role for member in team.members}
    blueprint = WorkflowBlueprint(
        name="p002-aggregate",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role="coordinator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=(
                    {"execution_mode": "subagent"}
                    if mode == "subagent"
                    else {"execution_mode": "team", "mas_team": team.model_dump(mode="json")}
                ),
            ),
        ),
    )
    session = await service.create_session(blueprint)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, NODE_KEY)
    parent = await service.start_node_execution(
        session.id,
        NODE_KEY,
        harness_id=HARNESS_ID,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-parent",
    )
    for index, actor in enumerate(members):
        kwargs = _admission_kwargs(session.id, parent.id)
        trace = f"trace-parent:child:{index}:{actor}"
        kwargs.update(
            turn_index=index,
            actor_id=actor,
            trace_id=trace,
            interaction_kind="subagent" if mode == "subagent" else "team",
            protocol_mode=None if mode == "subagent" else team.protocol.mode.value,
            topology=None if mode == "subagent" else team.protocol.topology.value,
            member_ids=(
                members if mode == "subagent" else tuple(member.id for member in team.members)
            ),
            team_id=None if mode == "subagent" else team.id,
            workspace_id=None if team.workspace is None else team.workspace.id,
        )
        kwargs["request_payload"]["role"] = roles.get(actor, actor)
        kwargs["request_payload"]["parent_context"]["metadata"]["member_id"] = actor
        interaction = await control.admit_child_execution(session.id, **kwargs)
        turn = interaction.turn_by_index(index)
        assert turn is not None and turn.attempt_id is not None
        content = contents[index]
        outcome = _outcome(session_id=session.id, child_execution_id=turn.attempt_id)
        outcome = outcome.model_copy(
            update={
                "trace_id": trace,
                "final_result": content,
                "report": outcome.report.model_copy(
                    update={
                        "agent_id": roles.get(actor, actor),
                        "trace_id": trace,
                        "output": {"text": content},
                    }
                ),
            }
        )
        committed = await control.consume_child_execution_outcome(
            session.id,
            interaction_id=interaction.id,
            turn_index=index,
            outcome=outcome,
            decision=(
                project_coordination_decision_from_outcome(outcome)
                if adaptive and actor == "lead"
                else None
            ),
        )
        assert committed.committed_gate_result is not None
        assert committed.admitted_outcome_digest == outcome.canonical_digest()
    valid = (
        {
            "vote": build_vote_outcome(
                [
                    member_vote_record(
                        agent_id=a, raw=raw, declared_options=team.protocol.vote_options
                    )
                    for a, raw in zip(("writer", "lead"), contents, strict=True)
                ],
                arbitration=ArbitrationStrategy.MAJORITY,
                declared_options=team.protocol.vote_options,
            )
        }
        if mode == "vote"
        else {"coordinator": CoordinatorOutcome(coordinator_id="lead", summary="Agent summary")}
    )
    if mode == "subagent" or team.protocol.aggregation.value == "collect":
        valid = {}
    return control, service, session.id, parent.id, interaction.id, valid, store


def forged(valid: dict[str, Any], field: str) -> dict[str, Any]:
    if "coordinator" in valid:
        updates = (
            {"summary": "caller invented"} if field == "summary" else {"coordinator_id": "outsider"}
        )
        return {"coordinator": valid["coordinator"].model_copy(update=updates)}
    vote = valid["vote"]
    updates = {
        "tally": {"tally": {"no": 99}, "winner": "no", "winner_count": 99},
        "ballot": {"votes": (vote.votes[0].model_copy(update={"raw": "no", "canonical": "no"}),)},
        "mode": {},
    }[field]
    if field == "mode":
        return {"coordinator": CoordinatorOutcome(coordinator_id="lead", summary="yes")}
    return {"vote": vote.model_copy(update=updates)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "field"),
    [
        ("coordinator", "summary"),
        ("coordinator", "producer"),
        ("vote", "tally"),
        ("vote", "ballot"),
        ("vote", "mode"),
    ],
)
async def test_first_commit_rejects_forged_aggregate_without_any_session_write(
    mode: str,
    field: str,
) -> None:
    control, service, sid, eid, iid, valid, _ = await gated_team(mode)
    before = (await service.get_session(sid)).model_dump(mode="json")
    error = None
    try:
        await control.commit_interaction_result(
            sid, interaction_id=iid, execution_id=eid, **forged(valid, field)
        )
    except RuntimeError as exc:
        error = exc
    after = (await service.get_session(sid)).model_dump(mode="json")
    assert after == before, {
        "mode": mode,
        "field": field,
        "error": str(error),
        "outcome": after["durable_interactions"][iid]["outcome"],
    }
    assert error is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["coordinator", "vote"])
async def test_conflicting_completed_replay_preserves_complete_session(mode: str) -> None:
    control, service, sid, eid, iid, valid, _ = await gated_team(mode)
    await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError, match="conflict"):
        await control.commit_interaction_result(
            sid,
            interaction_id=iid,
            execution_id=eid,
            **forged(valid, "summary" if mode == "coordinator" else "tally"),
        )
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("completed", "corruption"),
    [
        pytest.param(False, "missing-team", id="missing-team-first"),
        pytest.param(True, "missing-team", id="missing-team-replay"),
        pytest.param(False, "wrong-team", id="wrong-team-first"),
        pytest.param(True, "wrong-team", id="wrong-team-replay"),
        pytest.param(False, "wrong-message", id="wrong-message-first"),
        pytest.param(True, "wrong-message", id="wrong-message-replay"),
    ],
)
async def test_aggregate_rechecks_admitted_source_on_first_and_replay(
    completed: bool,
    corruption: str,
) -> None:
    control, service, sid, eid, iid, valid, store = await gated_team("coordinator")
    if completed:
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    damaged = await service.get_session(sid)
    if corruption == "wrong-message":
        interaction = damaged.durable_interactions[iid]
        message = interaction.messages[-1].model_copy(
            update={"content": "different durable content"}
        )
        damaged.durable_interactions[iid] = interaction.model_copy(
            update={"messages": (*interaction.messages[:-1], message)}
        )
    else:
        node = damaged.workflow_blueprint.nodes[0]
        config = (
            {}
            if corruption == "missing-team"
            else {
                "execution_mode": "team",
                "mas_team": team_for("coordinator")
                .model_copy(update={"id": "wrong-team"})
                .model_dump(mode="json"),
            }
        )
        damaged.workflow_blueprint = damaged.workflow_blueprint.model_copy(
            update={"nodes": (node.model_copy(update={"config": config}),)}
        )
        damaged.workflow_digest = workflow_blueprint_digest(damaged.workflow_blueprint)
    await store.put(damaged)
    before = (await service.get_session(sid)).model_dump(mode="json")
    error = None
    try:
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    except RuntimeError as exc:
        error = exc
    assert error is not None, {"completed": completed, "corruption": corruption}
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["coordinator", "vote"])
async def test_bound_aggregate_round_trips_sqlite_and_replay_is_exact(
    mode: str,
    tmp_path: Path,
) -> None:
    path = tmp_path / "aggregate.sqlite"
    control, service, sid, eid, iid, valid, _ = await gated_team(mode, SqliteSessionStore(path))
    committed = await control.commit_interaction_result(
        sid, interaction_id=iid, execution_id=eid, **valid
    )
    before = (await service.get_session(sid)).model_dump(mode="json")
    reopened = SessionService(SqliteSessionStore(path))
    assert (await reopened.get_session(sid)).model_dump(mode="json") == before
    replay = await ControlPlane(reopened, gate_fn=gate_fn()).commit_interaction_result(
        sid, interaction_id=iid, execution_id=eid, **valid
    )
    assert replay == committed
    assert (await reopened.get_session(sid)).model_dump(mode="json") == before
    assert len(replay.turns) == len(replay.messages) == (3 if mode == "coordinator" else 2)
    assert len(replay.decisions) == (2 if mode == "coordinator" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["coordinator", "vote"])
async def test_real_team_episode_sqlite_restart_does_not_reinvoke_agents(
    mode: str, tmp_path: Path
) -> None:
    path = tmp_path / "team-production.sqlite"
    blueprint = WorkflowBlueprint(
        name="p002-team-production",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role="coordinator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={
                    "execution_mode": "team",
                    "mas_team": team_for(mode).model_dump(mode="json"),
                },
            ),
        ),
    )
    scripted = ("yes", "yes") if mode == "vote" else COORDINATOR_CONTENTS
    provider = MockProvider(scripted=[ScriptedTurn(content=text) for text in scripted])
    service = SessionService(SqliteSessionStore(path))
    agent = OrchestratorAgent(provider, ControlPlane(service, gate_fn=gate_fn()), blueprint)
    session = await agent.start_session()
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status.value == "completed"
    assert len(provider.invocations) == len(scripted)
    interaction = next(iter(stored.durable_interactions.values()))
    assert interaction.outcome is not None
    if mode == "vote":
        assert interaction.outcome.vote.tally == {"yes": 2}
    else:
        assert interaction.outcome.coordinator.summary == "Agent summary"
    before = stored.model_dump(mode="json")
    fresh_service = SessionService(SqliteSessionStore(path))
    fresh_provider = MockProvider()
    fresh_agent = OrchestratorAgent(
        fresh_provider, ControlPlane(fresh_service, gate_fn=gate_fn()), blueprint
    )
    await fresh_agent.run_session(session.id)
    assert fresh_provider.invocations == []
    assert (await fresh_service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("completed", [False, True], ids=["first", "replay"])
@pytest.mark.parametrize(
    "corruption",
    [
        "interaction-id",
        "interaction-session",
        "interaction-parent",
        "team-id",
        "mode",
        "topology",
        "members-order",
        "workspace",
        "kind-omitted",
        "turn-id",
        "turn-interaction",
        "turn-parent",
        "turn-attempt",
        "turn-digest",
        "missing-outcome",
        "gate-policy",
        "gate-authorization",
        "message-id",
        "message-interaction",
        "message-sender",
        "message-role",
        "message-index",
        "extra-message",
        "duplicate-turn",
        "producer-role",
        "report-node",
        "workflow-digest",
    ],
)
async def test_damaged_source_is_rejected_before_first_and_replay_write(
    completed: bool,
    corruption: str,
) -> None:
    control, service, sid, eid, iid, valid, store = await gated_team("coordinator")
    if completed:
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    damaged = await service.get_session(sid)
    interaction = damaged.durable_interactions[iid]
    changes: dict[str, Any] = {}
    outer = {
        "interaction-id": {"id": "other-interaction"},
        "interaction-session": {"session_id": "other-session"},
        "interaction-parent": {"execution_id": "other-parent"},
        "team-id": {"team_id": "other-team"},
        "mode": {"protocol_mode": "vote"},
        "topology": {"topology": "broadcast"},
        "members-order": {"member_ids": tuple(reversed(interaction.member_ids))},
        "workspace": {"workspace_id": "other-workspace"},
        "kind-omitted": {"interaction_kind": "subagent"},
    }
    turn = interaction.turns[-1]
    message = interaction.messages[-1]
    if corruption in outer:
        changes = outer[corruption]
        if corruption == "kind-omitted":
            valid = {}
    elif corruption == "workflow-digest":
        damaged.workflow_digest = "0" * 64
    elif corruption.startswith("message-"):
        updates = {
            "message-id": {"id": "other-message"},
            "message-interaction": {"interaction_id": "other-interaction"},
            "message-sender": {"sender": "outsider"},
            "message-role": {"role": MessageRole.SYSTEM},
            "message-index": {"turn_index": 0},
        }[corruption]
        changes["messages"] = (*interaction.messages[:-1], message.model_copy(update=updates))
    elif corruption == "extra-message":
        changes["messages"] = (*interaction.messages, message)
    elif corruption == "duplicate-turn":
        changes["turns"] = (
            *interaction.turns,
            turn.model_copy(update={"turn_index": len(interaction.turns)}),
        )
    else:
        updates = {
            "turn-id": {"id": "other-turn"},
            "turn-interaction": {"interaction_id": "other-interaction"},
            "turn-parent": {"parent_execution_id": "other-parent"},
            "turn-attempt": {"attempt_id": "other-attempt"},
            "turn-digest": {"admitted_outcome_digest": "0" * 64},
            "missing-outcome": {"admitted_outcome": None},
            "gate-policy": {
                "gate_policy": BUILTIN_NO_GATE_POLICY.model_copy(
                    update={"profile_version": "other"}
                )
            },
        }.get(corruption, {})
        if corruption == "gate-authorization":
            updates["committed_gate_result"] = turn.committed_gate_result.model_copy(
                update={"authorized_proposal_digest": None}
            )
        elif corruption in {"producer-role", "report-node"}:
            outcome = turn.admitted_outcome
            outcome = outcome.model_copy(
                update={
                    "report": outcome.report.model_copy(
                        update=(
                            {"agent_id": "lead"}
                            if corruption == "producer-role"
                            else {"node_key": "other-node"}
                        )
                    ),
                }
            )
            digest = outcome.canonical_digest()
            gate = turn.committed_gate_result
            updates.update(
                admitted_outcome=outcome,
                admitted_outcome_digest=digest,
                committed_gate_result=gate.model_copy(
                    update={
                        "subject": gate.subject.model_copy(update={"outcome_digest": digest}),
                    }
                ),
            )
        changes["turns"] = (*interaction.turns[:-1], turn.model_copy(update=updates))
    damaged.durable_interactions[iid] = interaction.model_copy(update=changes)
    await store.put(damaged)
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError):
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["coordinator", "vote"])
@pytest.mark.parametrize("completed", [False, True], ids=["first", "replay"])
@pytest.mark.parametrize("field", ["omit", "both", "schema", "schema-bool"])
async def test_required_typed_outcome_cannot_be_omitted_or_malformed(
    mode: str,
    completed: bool,
    field: str,
) -> None:
    control, service, sid, eid, iid, valid, _ = await gated_team(mode)
    if completed:
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    if field == "omit":
        requested = {}
    elif field == "both":
        requested = dict(valid)
        requested.update(
            coordinator=CoordinatorOutcome(coordinator_id="lead", summary="Agent summary"),
            vote=build_vote_outcome([], arbitration=ArbitrationStrategy.MAJORITY),
        )
    else:
        name, value = next(iter(valid.items()))
        requested = {
            name: value.model_copy(update={"schema_version": True if field == "schema-bool" else 2})
        }
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError):
        await control.commit_interaction_result(
            sid, interaction_id=iid, execution_id=eid, **requested
        )
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["collect", "subagent"])
@pytest.mark.parametrize("completed", [False, True], ids=["first", "replay"])
async def test_collect_and_subagent_need_no_typed_aggregation_and_reject_injection(
    mode: str,
    completed: bool,
) -> None:
    team = TeamSpec(
        id="team-a",
        members=team_for("coordinator").members,
        protocol=CollaborationProtocol(topology="pipeline", aggregation="collect"),
    )
    control, service, sid, eid, iid, valid, _ = await gated_team(mode, team=team)
    assert valid == {}
    if completed:
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid)
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError):
        await control.commit_interaction_result(
            sid,
            interaction_id=iid,
            execution_id=eid,
            coordinator=CoordinatorOutcome(coordinator_id="lead", summary="Agent summary"),
        )
    assert (await service.get_session(sid)).model_dump(mode="json") == before
    committed = await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid)
    assert committed.outcome is None
    before = (await service.get_session(sid)).model_dump(mode="json")
    assert (
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid)
        == committed
    )
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["missing-options", "tie"])
async def test_unproven_vote_decision_fails_closed(kind: str) -> None:
    team = team_for("vote")
    if kind == "missing-options":
        team = team.model_copy(
            update={"protocol": team.protocol.model_copy(update={"vote_options": ()})}
        )
    contents = ("yes", "no") if kind == "tie" else ("yes", "yes")
    control, service, sid, eid, iid, valid, _ = await gated_team(
        "vote", team=team, contents=contents
    )
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError, match=r"options|tied"):
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_invalid_ballots_preserve_no_winner_without_inventing_success() -> None:
    control, service, sid, eid, iid, valid, _ = await gated_team(
        "vote",
        contents=("undecided", "not an option"),
    )
    committed = await control.commit_interaction_result(
        sid, interaction_id=iid, execution_id=eid, **valid
    )
    vote = committed.outcome.vote
    assert vote.winner is None and vote.winner_count == 0 and vote.tally == {}
    assert len(vote.invalid) == 2 and all(not record.valid for record in vote.votes)
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError):
        await control.commit_interaction_result(
            sid,
            interaction_id=iid,
            execution_id=eid,
            vote=vote.model_copy(update={"winner": "yes", "winner_count": 2, "tally": {"yes": 2}}),
        )
    assert (await service.get_session(sid)).model_dump(mode="json") == before
    assert all(turn.committed_gate_result is not None for turn in committed.turns)


@pytest.mark.asyncio
async def test_accepted_nested_vote_payloads_have_no_external_alias_to_durable_result() -> None:
    control, service, sid, eid, iid, valid, _ = await gated_team("vote")
    committed = await control.commit_interaction_result(
        sid, interaction_id=iid, execution_id=eid, **valid
    )
    before = (await service.get_session(sid)).model_dump(mode="json")
    valid["vote"].tally["yes"] = 999
    assert committed.outcome.vote.tally == {"yes": 2}
    committed.outcome.vote.tally["yes"] = 888
    payload = committed.outcome.vote.as_payload()
    payload["votes"][0]["canonical"] = "no"
    fetched = await service.get_session(sid)
    fetched.durable_interactions[iid].outcome.vote.tally["yes"] = 777
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("completed", [False, True], ids=["first", "replay"])
@pytest.mark.parametrize(
    "field",
    [
        "winner",
        "winner-count",
        "arbitration",
        "tie",
        "tied-options",
        "raw",
        "canonical",
        "valid",
        "invalid",
        "tally-bool",
    ],
)
async def test_every_vote_fact_is_bound_to_committed_ballots(completed: bool, field: str) -> None:
    control, service, sid, eid, iid, valid, _ = await gated_team("vote")
    if completed:
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    vote = valid["vote"]
    updates = {
        "winner": {"winner": "no"},
        "winner-count": {"winner_count": 99},
        "arbitration": {"arbitration": "unanimity"},
        "tie": {"tie": True},
        "tied-options": {"tied_options": ("yes", "no")},
        "invalid": {"invalid": (vote.votes[0],)},
        "tally-bool": {"tally": {"yes": True}},
    }.get(field, {})
    if field in {"raw", "canonical", "valid"}:
        ballot = vote.votes[0].model_copy(update={field: False if field == "valid" else "no"})
        updates["votes"] = (ballot, *vote.votes[1:])
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError):
        await control.commit_interaction_result(
            sid,
            interaction_id=iid,
            execution_id=eid,
            vote=vote.model_copy(update=updates),
        )
    assert (await service.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_sqlite_reopen_rejects_damaged_completed_source_without_write(tmp_path: Path) -> None:
    path = tmp_path / "damaged-replay.sqlite"
    control, service, sid, eid, iid, valid, store = await gated_team(
        "coordinator", SqliteSessionStore(path)
    )
    await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    damaged = await service.get_session(sid)
    interaction = damaged.durable_interactions[iid]
    damaged.durable_interactions[iid] = interaction.model_copy(
        update={
            "messages": (
                interaction.messages[0],
                interaction.messages[1].model_copy(
                    update={"interaction_id": "other-interaction"},
                ),
                *interaction.messages[2:],
            ),
        }
    )
    await store.put(damaged)
    reopened = SessionService(SqliteSessionStore(path))
    before = (await reopened.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError):
        await ControlPlane(reopened, gate_fn=gate_fn()).commit_interaction_result(
            sid,
            interaction_id=iid,
            execution_id=eid,
            **valid,
        )
    assert (await reopened.get_session(sid)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["coordinator", "vote"])
async def test_replay_revalidates_stored_schema_even_when_python_equality_matches(
    mode: str,
) -> None:
    control, service, sid, eid, iid, valid, store = await gated_team(mode)
    await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    damaged = await service.get_session(sid)
    interaction = damaged.durable_interactions[iid]
    name, outcome = next(iter(valid.items()))
    damaged.durable_interactions[iid] = interaction.model_copy(
        update={
            "outcome": interaction.outcome.model_copy(
                update={
                    name: outcome.model_copy(update={"schema_version": True}),
                }
            ),
        }
    )
    await store.put(damaged)
    before = (await service.get_session(sid)).model_dump(mode="json")
    with pytest.raises(RuntimeError, match="payload is invalid"):
        await control.commit_interaction_result(sid, interaction_id=iid, execution_id=eid, **valid)
    assert (await service.get_session(sid)).model_dump(mode="json") == before
