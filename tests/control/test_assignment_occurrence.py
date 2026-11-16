"""Control task occurrence boundaries are independent of execution and content."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    CheckStatus,
    ControlPlane,
    EffectRequestError,
    EffectRequestScope,
    EffectRequestStatus,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    HumanDecision,
    InMemorySessionStore,
    InvalidTransitionError,
    NodeResolution,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SessionOrchestration,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
    durable_interaction_id,
)
from hydramind.control.episode_checks import node_spec_digest
from hydramind.harness import ToolCall
from hydramind.orchestration.agent_tools import AgentToolExecutor, EffectRequestRedeliveryRef
from tests.control.test_control_plane import _gated_setup
from tests.control.test_session_service import _goal_proposal_variant
from tests.goal_control import goal_execution_profile, goal_session_service
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry


def _declared_member_config():
    # Durable member-turn responsibilities remain in the explicit TEAM path.
    return {"execution_mode": "team", "tools": ["test.echo"], "mas_team": {
        "id": "assignment-members", "members": [{"id": "worker", "role": "worker"}],
        "protocol": {"topology": "pipeline"},
    }}


def _workflow(role: str = "alpha", *, removed: bool = False) -> WorkflowBlueprint:
    return WorkflowBlueprint(name="task-occurrence-control", nodes=(
        *((WorkflowNodeSpec(key="work", role=role, gate_policy=BUILTIN_NO_GATE_POLICY),)
          if not removed else ()),
        WorkflowNodeSpec(key="dependent", role="dependent", requires=() if removed else ("work",),
                         gate_policy=BUILTIN_NO_GATE_POLICY),
        WorkflowNodeSpec(key="unrelated", role="unrelated", gate_policy=BUILTIN_NO_GATE_POLICY),
    ))


async def _revise(service: SessionService, session_id: str, workflow: WorkflowBlueprint):
    session = await service.get_session(session_id)
    return await service.apply_workflow_revision(session_id, WorkflowRevision(
        expected_base_digest=session.workflow_digest, revised_blueprint=workflow,
        reason="admitted task change",
    ))


async def _open(service: SessionService, session_id: str):
    return await ControlPlane(service).open_node_execution(
        session_id, "work", harness_id="assignment-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="trace-assignment",
    )


async def _child(control: ControlPlane, service: SessionService, session_id: str, parent):
    node = (await service.get_session(session_id)).nodes["work"]
    assert parent.assignment_id is not None
    assert parent.assignment_id == node.assignment_id
    return await control.admit_child_execution(
        session_id, interaction_id=durable_interaction_id(session_id, "work", parent.assignment_id),
        node_key="work", execution_id=parent.id, interaction_kind="team", turn_index=0,
        actor_id="worker", request_payload={"input": "persistent-request-431"},
        team_id="assignment-members", protocol_mode="team", topology="pipeline", member_ids=("worker",),
        harness_id=parent.harness_id, trace_id=f"{parent.id}:child", lease_owner=parent.id,
        lease_token=f"token-{parent.id}",
    )


async def _load_historical_effect(service, session_id, execution_id, call_id, value, *, dispatched=False):
    from hydramind.control.effect_requests import effect_intent_digest, redacted_effect_projection
    from hydramind.control.models import EffectRequest, ToolExecution

    # This is an already-admitted baseline 106abb0 fact. New runtime must not
    # manufacture new effect work after the final Gate/stop to set up history.
    session = await service.get_session(session_id)
    attempt = next(item for node in session.nodes.values() for item in node.attempts
                   if item.id == execution_id)
    scope = EffectRequestScope(risk_class="local", side_effect_class="pure", idempotency_scope="test")
    arguments = {"value": value}
    digest = effect_intent_digest("test.echo", arguments, scope)
    now = attempt.started_at
    request = EffectRequest(
        request_id=f"historical-{call_id}", session_id=session_id, node_key=attempt.node_key,
        execution_id=attempt.id, assignment_id=attempt.assignment_id, tool_call_id=call_id,
        tool_name="test.echo", round_no=1, trace_id=attempt.trace_id, intent_digest=digest,
        effect_scope=scope, redacted_projection=redacted_effect_projection("test.echo", arguments),
        status=EffectRequestStatus.DISPATCHED if dispatched else EffectRequestStatus.PREPARED,
        prepared_at=now, dispatched_at=now if dispatched else None,
    )
    session.effect_requests[request.request_id] = request
    if dispatched:
        attempt.tool_executions.append(ToolExecution(
            effect_request_id=request.request_id, node_key=attempt.node_key,
            execution_id=attempt.id, trace_id=attempt.trace_id, tool_call_id=call_id,
            tool_name=request.tool_name, round_no=request.round_no,
            arguments=request.redacted_projection["arguments"], started_at=now,
            metadata={"effect_request_id": request.request_id, "intent_digest": digest},
        ))
    await service._sessions.put(session)
    return request


@pytest.mark.asyncio
async def test_initial_goal_occurrence_is_the_actual_initial_decision_fact() -> None:
    service = goal_session_service(InMemorySessionStore())
    session = await service.create_goal_session(
        _goal_proposal_variant("valid"), effective_execution_profile=goal_execution_profile(),
        orchestration=SessionOrchestration.AUTONOMOUS,
    )
    assert len(session.decisions) == 1
    assert {node.assignment_id for node in session.nodes.values()} == {session.decisions[0].id}


@pytest.mark.asyncio
@pytest.mark.parametrize("sqlite", [False, True])
async def test_control_binding_roundtrip_and_metadata_cannot_create_authority(tmp_path, sqlite) -> None:
    path = tmp_path / "assignments.db"
    store = SqliteSessionStore(path) if sqlite else InMemorySessionStore()
    service = SessionService(store)
    workflow = WorkflowBlueprint(name="child", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    parent = await _open(service, session.id)
    control = ControlPlane(service)
    interaction = await _child(control, service, session.id, parent)
    turn = interaction.turns[0]
    request = await control.prepare_effect_request(
        session.id, turn.attempt_id, tool_call_id="persistent-effect-432", tool_name="test.echo",
        round_no=1, arguments={"value": 432}, effect_scope=EffectRequestScope(risk_class="local", side_effect_class="pure", idempotency_scope="test"),
    )
    await service.update_session_metadata(session.id, {
        "workflow_revisions": [{"assignment_id": "forged-task-433"}],
        "assignment_id": "forged-task-434",
    })
    reopened = SessionService(SqliteSessionStore(path)) if sqlite else service
    stored = await reopened.get_session(session.id)
    binding = stored.nodes["work"].assignment_id
    assert binding is not None and binding == parent.assignment_id == interaction.assignment_id
    assert request.assignment_id == binding
    assert stored.effect_requests[request.request_id].assignment_id == binding
    assert RuntimeSession.model_validate_json(stored.model_dump_json()) == stored
    payload = stored.model_dump(mode="json")
    payload["nodes"]["work"].pop("assignment_id")
    payload["nodes"]["work"]["attempts"][0].pop("assignment_id")
    payload["durable_interactions"][interaction.id].pop("assignment_id")
    payload["effect_requests"][request.request_id].pop("assignment_id")
    unbound = RuntimeSession.model_validate_json(json.dumps(payload))
    assert RuntimeSession.model_validate_json(json.dumps(payload)) == unbound
    assert unbound.nodes["work"].assignment_id is None
    assert unbound.nodes["work"].attempts[0].assignment_id is None
    assert unbound.durable_interactions[interaction.id].assignment_id is None
    assert unbound.effect_requests[request.request_id].assignment_id is None


@pytest.mark.asyncio
async def test_missing_control_binding_fails_before_start_without_repair_or_write() -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    session = await service.create_session(_workflow(), orchestration=SessionOrchestration.DECLARED)
    session.nodes["work"].assignment_id = None
    await store.put(session)
    before = await service.get_session(session.id)
    for operation in (service.start_node(session.id, "work"), service.start_attempt(
        session.id, "work", harness_id="assignment-test-harness", lease_mode=ExecutionLeaseMode.NO_LEASE,
    )):
        with pytest.raises(InvalidTransitionError, match="assignment binding is missing"):
            await operation
    assert await service.get_session(session.id) == before


@pytest.mark.asyncio
async def test_revision_a_b_a_downstream_invalidation_unrelated_and_readd_boundaries() -> None:
    service = SessionService(InMemorySessionStore())
    first = await service.create_session(_workflow(), orchestration=SessionOrchestration.DECLARED)
    parent = await _open(service, first.id)
    await service.abort_node_execution(first.id, parent.id, lease_token=None, reason="runtime crash")
    second = await _revise(service, first.id, _workflow("beta"))
    third = await _revise(service, first.id, _workflow("alpha"))
    assert node_spec_digest(first.workflow_blueprint.node_spec("work")) == node_spec_digest(
        third.workflow_blueprint.node_spec("work"))
    assert len({first.nodes["work"].assignment_id, second.nodes["work"].assignment_id,
                third.nodes["work"].assignment_id}) == 3
    assert node_spec_digest(first.workflow_blueprint.node_spec("dependent")) == node_spec_digest(
        third.workflow_blueprint.node_spec("dependent"))
    assert len({first.nodes["dependent"].assignment_id, second.nodes["dependent"].assignment_id,
                third.nodes["dependent"].assignment_id}) == 3
    assert first.nodes["unrelated"].assignment_id == third.nodes["unrelated"].assignment_id
    assert third.nodes["work"].attempts[0].assignment_id == parent.assignment_id
    removed = await _revise(service, first.id, _workflow(removed=True))
    assert removed.nodes["work"].assignment_id == third.nodes["work"].assignment_id
    readded = await _revise(service, first.id, _workflow())
    assert readded.nodes["work"].assignment_id != removed.nodes["work"].assignment_id
    assert readded.nodes["work"].attempts == third.nodes["work"].attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("requires_accept", [False, True])
async def test_general_requeue_and_accept_original_requeue_preserve_task(requires_accept) -> None:
    _service, session, control = await _gated_setup(
        name="ordinary-requeue-435", status=CheckStatus.FAILED if requires_accept else CheckStatus.PASSED,
    )
    parent = await control.open_node_execution(
        session.id, "only", harness_id="assignment-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="requeue-trace",
    )
    report = AgentReport(node_key="only", agent_id=session.workflow_blueprint.node_spec("only").role, harness_id=parent.harness_id,
                         execution_id=parent.id, trace_id=parent.trace_id)
    result = await control.consume_execution_outcome(session.id, ExecutionEpisodeOutcome(
        session_id=session.id, node_key="only", execution_id=parent.id,
        trace_id=parent.trace_id, harness_id=parent.harness_id, report=report,
        proposed_transitions=(ProposedStateTransition(
            node_key="only", kind=ProposedTransitionKind.REQUEUE, reason="unfinished same task",
        ),),
    ))
    if requires_accept:
        assert result.gate is not None
        await control.submit_decision(session.id, HumanDecision(
            decision_id="accept-original-requeue-436", gate_id=result.gate.id,
            resolution=NodeResolution.ACCEPT, actor="owner", accepted_checks=("ordinary-requeue-435",),
        ))
    fresh = await control.open_node_execution(
        session.id, "only", harness_id=parent.harness_id,
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="requeue-fresh-trace",
    )
    assert fresh.id != parent.id
    assert fresh.assignment_id == parent.assignment_id == session.nodes["only"].assignment_id


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["prepared", "dispatched"])
async def test_revised_task_rejects_old_execution_prepare_dispatch_complete_without_writes(stage) -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_workflow(), orchestration=SessionOrchestration.DECLARED)
    old = await _open(service, session.id)
    request = await service.prepare_effect_request(
        session.id, old.id, tool_call_id="late-effect-437", tool_name="test.echo", round_no=1,
        arguments={"value": 437}, effect_scope=EffectRequestScope(risk_class="local", side_effect_class="pure", idempotency_scope="test"),
    )
    if stage == "dispatched":
        await service.mark_effect_request_dispatched(
            session.id, request.request_id, execution_id=old.id,
            tool_call_id=request.tool_call_id, intent_digest=request.intent_digest,
        )
    await service.abort_node_execution(session.id, old.id, lease_token=None, reason="runtime interruption")
    await _revise(service, session.id, _workflow("revised"))
    before = await service.get_session(session.id)
    operations = (
        service.prepare_effect_request(
            session.id, old.id, tool_call_id="new-late-effect", tool_name="test.echo", round_no=2,
            arguments={"value": 438}, effect_scope=EffectRequestScope(risk_class="local", side_effect_class="pure", idempotency_scope="test"),
        ),
        service.prepare_effect_request(
            session.id, old.id, request_id=request.request_id, tool_call_id=request.tool_call_id,
            tool_name=request.tool_name, round_no=1, arguments={"value": 437},
            effect_scope=request.effect_scope,
        ),
        service.mark_effect_request_dispatched(
            session.id, request.request_id, execution_id=old.id,
            tool_call_id=request.tool_call_id, intent_digest=request.intent_digest,
        ),
        service.complete_effect_request(
            session.id, request.request_id, execution_id=old.id, tool_call_id=request.tool_call_id,
            intent_digest=request.intent_digest, is_error=False, result_content="late success-439",
        ),
    )
    for index, operation in enumerate(operations):
        with pytest.raises(EffectRequestError, match="assignment" if index < 3 else "cannot complete"):
            await operation
        assert await service.get_session(session.id) == before
    assert (await service.get_effect_request(session.id, request.request_id)).assignment_id == old.assignment_id


@pytest.mark.asyncio
async def test_sqlite_child_reclaim_reads_old_terminal_request_but_cannot_write_as_old_execution(tmp_path) -> None:
    path = tmp_path / "reclaim-effects.db"
    service = SessionService(SqliteSessionStore(path))
    workflow = WorkflowBlueprint(name="child-reclaim", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    control = ControlPlane(service)
    old = await _open(service, session.id)
    interaction = await _child(control, service, session.id, old)
    old_child = interaction.turns[0].attempt_id
    assert old_child is not None
    calls = []
    tools = _echo_registry(calls)

    async def emit(*args, **kwargs):
        pass

    call = ToolCall(id="reclaim-effect-call-440", name="test.echo", arguments={"value": 440})
    executor = AgentToolExecutor(control=control, tool_runner=tools, emit_trace=emit)
    first = await executor.execute_tool_round(
        session_id=session.id, node_key="work", execution_id=old_child,
        trace_id="reclaim-old-child", tool_calls=(call,), round_no=1, agent_role="worker",
        tool_context=tools.context_for_node("work", "worker"), origin=None,
    )
    assert calls == [440]
    request = next(iter((await service.get_session(session.id)).effect_requests.values()))
    prepared = await service.prepare_effect_request(
        session.id, old_child, tool_call_id="unexecuted-child-effect", tool_name="test.echo",
        round_no=2, arguments={"value": 441}, effect_scope=EffectRequestScope(risk_class="local", side_effect_class="pure", idempotency_scope="test"),
    )
    await service.abort_node_execution(session.id, old.id, lease_token=None, reason="child worker crash")
    service = SessionService(SqliteSessionStore(path))
    control = ControlPlane(service)
    fresh = await _open(service, session.id)
    reclaimed = await _child(control, service, session.id, fresh)
    fresh_child = reclaimed.turns[0].attempt_id
    assert fresh_child is not None and fresh_child != old_child
    assert reclaimed.assignment_id == request.assignment_id == fresh.assignment_id == old.assignment_id
    executor = AgentToolExecutor(control=control, tool_runner=tools, emit_trace=emit)
    replay = await executor.execute_tool_round(
        session_id=session.id, node_key="work", execution_id=fresh_child,
        trace_id="reclaim-new-child", tool_calls=(call,), round_no=1, agent_role="worker",
        tool_context=tools.context_for_node("work", "worker"), origin=None,
        effect_request_redeliveries=(EffectRequestRedeliveryRef(
            round_no=1, call_index=0, tool_call_id=call.id, request_id=request.request_id,
        ),),
    )
    assert replay == first
    assert calls == [440]
    stored = await service.get_session(session.id)
    assert stored.effect_requests[request.request_id].execution_id == old_child
    assert stored.effect_requests[request.request_id].status is EffectRequestStatus.SUCCEEDED
    before = stored.model_dump(mode="json")
    with pytest.raises(EffectRequestError, match="prepared effect request"):
        await service.prepare_effect_request(
            session.id, fresh_child, request_id=prepared.request_id,
            tool_call_id=prepared.tool_call_id, tool_name=prepared.tool_name, round_no=2,
            arguments={"value": 441}, effect_scope=prepared.effect_scope,
        )
    with pytest.raises(EffectRequestError):
        await service.mark_effect_request_dispatched(
            session.id, prepared.request_id, execution_id=old_child,
            tool_call_id=prepared.tool_call_id, intent_digest=prepared.intent_digest,
        )
    assert (await service.get_session(session.id)).model_dump(mode="json") == before


def test_assignment_address_uses_unambiguous_full_scope() -> None:
    assert durable_interaction_id("a:b", "c", "d") != durable_interaction_id("a", "b:c", "d")
    assert durable_interaction_id("a", "b", "c:d") != durable_interaction_id("a", "b:c", "d")
    assert durable_interaction_id("a", "b", "c") == durable_interaction_id("a", "b", "c")
    with pytest.raises(ValueError):
        durable_interaction_id("a", "b", "")


@pytest.mark.asyncio
async def test_complete_retains_legal_original_dispatched_fact_after_admitted_redo() -> None:
    service, session, control = await _gated_setup(name="late-result-442", status=CheckStatus.FAILED)
    parent = await control.open_node_execution(
        session.id, "only", harness_id="assignment-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="late-result-trace",
    )
    report = AgentReport(node_key="only", agent_id=session.workflow_blueprint.node_spec("only").role, harness_id=parent.harness_id,
                         execution_id=parent.id, trace_id=parent.trace_id)
    result = await control.consume_execution_outcome(session.id, ExecutionEpisodeOutcome(
        session_id=session.id, node_key="only", execution_id=parent.id, trace_id=parent.trace_id,
        harness_id=parent.harness_id, report=report,
        proposed_transitions=(ProposedStateTransition(node_key="only", kind=ProposedTransitionKind.COMPLETE),),
    ))
    assert result.gate is not None
    request = await _load_historical_effect(
        service, session.id, parent.id, "original-inflight-effect-443", 443, dispatched=True,
    )
    await control.submit_decision(session.id, HumanDecision(
        decision_id="explicit-redo-444", gate_id=result.gate.id, resolution=NodeResolution.REDO, actor="owner",
    ))
    before = await service.get_session(session.id)
    assert before.effect_requests[request.request_id].status is EffectRequestStatus.DISPATCHED
    finished = await service.complete_effect_request(
        session.id, request.request_id, execution_id=parent.id, tool_call_id=request.tool_call_id,
        intent_digest=request.intent_digest, is_error=False, result_content="original historic result-445",
    )
    after = await service.get_session(session.id)
    assert finished.assignment_id == parent.assignment_id != after.nodes["only"].assignment_id
    assert after.nodes["only"].assignment_id == before.nodes["only"].assignment_id
    assert after.nodes["only"].status == before.nodes["only"].status
    assert after.nodes["only"].attempts[0].output == before.nodes["only"].attempts[0].output
    assert after.effect_requests[request.request_id].status is EffectRequestStatus.SUCCEEDED
    assert after.nodes["only"].attempts[0].tool_executions[0].result_preview == {}


@pytest.mark.asyncio
async def test_main_same_spec_redo_uses_its_admitted_decision_fact() -> None:
    from tests.orchestration.test_goal_repair_runtime import (
        _autonomous_session_with_gate,
        _resolution,
    )

    control, session_id, gate = await _autonomous_session_with_gate()
    before = await control.service.get_session(session_id)
    old = before.nodes["work"].latest_attempt()
    reserved = await control.service.reserve_decision_round(session_id)
    after = await control.service.commit_orchestrator_decision(
        session_id, _resolution(reserved, gate, NodeResolution.REDO),
    )
    assert after.nodes["work"].assignment_id == after.decisions[-1].id != old.assignment_id
    assert after.decision_rounds_used == reserved.decision_rounds_used == before.decision_rounds_used + 1
    assert after.workflow_digest == before.workflow_digest
    assert after.nodes["work"].attempts[0].assignment_id == old.assignment_id
    fresh = await _open(control.service, session_id)
    assert fresh.assignment_id == after.decisions[-1].id
    assert fresh.node_spec_digest == old.node_spec_digest


@pytest.mark.asyncio
async def test_main_replace_only_binds_nodes_in_final_blueprint() -> None:
    from tests.orchestration.test_goal_repair_runtime import (
        _autonomous_session_with_gate,
        _goal_proposal,
        _resolution,
    )

    control, session_id, gate = await _autonomous_session_with_gate()
    before = await control.service.get_session(session_id)
    old = before.nodes["work"].latest_attempt()
    replacement = _goal_proposal().model_copy(update={"blueprint": WorkflowBlueprint(
        name="replacement-task", nodes=(WorkflowNodeSpec(
            key="replacement", role="replacement-worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        ),),
    )})
    old_request = await _load_historical_effect(
        control.service, session_id, old.id, "removed-task-effect-467", 467,
    )
    reserved = await control.service.reserve_decision_round(session_id)
    after = await control.service.commit_orchestrator_decision(
        session_id, _resolution(reserved, gate, NodeResolution.REPLACE, revision=replacement),
    )
    assert after.nodes["work"].assignment_id == before.nodes["work"].assignment_id == old.assignment_id
    assert after.nodes["replacement"].assignment_id == after.decisions[-1].id
    assert after.nodes["work"].attempts[0].assignment_id == old.assignment_id
    before_rejected_write = (await control.service.get_session(session_id)).model_dump(mode="json")
    with pytest.raises(EffectRequestError, match="assignment"):
        await control.service.mark_effect_request_dispatched(
            session_id, old_request.request_id, execution_id=old.id,
            tool_call_id=old_request.tool_call_id, intent_digest=old_request.intent_digest,
        )
    with pytest.raises(EffectRequestError, match="assignment"):
        await control.service.prepare_effect_request(
            session_id, old.id, tool_call_id="removed-task-new-effect-468", tool_name="test.echo",
            round_no=2, arguments={"value": 468}, effect_scope=old_request.effect_scope,
        )
    assert (await control.service.get_session(session_id)).model_dump(mode="json") == before_rejected_write


@pytest.mark.asyncio
async def test_live_child_claim_rejected_then_expired_node_recovery_keeps_assignment() -> None:
    from datetime import UTC, datetime, timedelta

    service = SessionService(InMemorySessionStore())
    workflow = WorkflowBlueprint(name="claim-boundary", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    control = ControlPlane(service)
    parent = await control.open_node_execution(
        session.id, "work", harness_id="assignment-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED, trace_id="leased-parent",
    )
    await service.grant_execution_lease(session.id, "work", parent.id, owner="worker-456", ttl_seconds=1)
    interaction = await _child(control, service, session.id, parent)
    before = await service.get_session(session.id)
    with pytest.raises(RuntimeError, match="live lease owner"):
        await control.admit_child_execution(
            session.id, interaction_id=interaction.id, node_key="work", execution_id=parent.id,
            interaction_kind="team", turn_index=0, actor_id="worker",
            request_payload={"input": "persistent-request-431"}, harness_id=parent.harness_id,
            team_id="assignment-members", protocol_mode="team", topology="pipeline", member_ids=("worker",),
            trace_id=f"{parent.id}:child", lease_owner="competing-worker-457",
        )
    assert await service.get_session(session.id) == before
    await service.recover_expired_node_executions(session.id, as_of=datetime.now(UTC) + timedelta(seconds=5))
    fresh = await _open(service, session.id)
    # A still-live child claim does not become stealable just because its parent expired.
    with pytest.raises(RuntimeError, match="parent_execution_id"):
        await _child(control, service, session.id, fresh)
    await service.recover_expired_turn_leases(
        session.id, as_of=datetime.now(UTC) + timedelta(seconds=125),
    )
    resumed = await _child(control, service, session.id, fresh)
    assert fresh.id != parent.id and fresh.assignment_id == parent.assignment_id == resumed.assignment_id
    assert resumed.id == interaction.id
    assert resumed.turns[0].parent_execution_id == fresh.id
    assert resumed.turns[0].attempt_id != interaction.turns[0].attempt_id


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["attempt", "interaction", "effect"])
async def test_unbound_existing_sources_cannot_authorize_child_or_effect(missing) -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    workflow = WorkflowBlueprint(name="unbound-source", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    control = ControlPlane(service)
    parent = await _open(service, session.id)
    interaction = await _child(control, service, session.id, parent)
    child_id = interaction.turns[0].attempt_id
    request = await service.prepare_effect_request(
        session.id, child_id, tool_call_id="unbound-old-effect-458", tool_name="test.echo",
        round_no=1, arguments={"value": 458}, effect_scope=EffectRequestScope(
            risk_class="local", side_effect_class="pure", idempotency_scope="test",
        ),
    )
    corrupted = await service.get_session(session.id)
    if missing == "attempt":
        corrupted.nodes["work"].attempts[0].assignment_id = None
    elif missing == "interaction":
        corrupted.durable_interactions[interaction.id] = interaction.model_copy(update={"assignment_id": None})
    else:
        corrupted.effect_requests[request.request_id].assignment_id = None
    await store.put(corrupted)
    before = await service.get_session(session.id)
    if missing == "effect":
        operation = service.prepare_effect_request(
            session.id, child_id, request_id=request.request_id, tool_call_id=request.tool_call_id,
            tool_name=request.tool_name, round_no=1, arguments={"value": 458}, effect_scope=request.effect_scope,
        )
    else:
        operation = _child(control, service, session.id, parent)
    with pytest.raises(RuntimeError, match="assignment"):
        await operation
    assert await service.get_session(session.id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("id", "wrong-address-459"), ("session_id", "wrong-session-460"),
    ("node_key", "wrong-node-461"), ("assignment_id", "wrong-assignment-462"),
])
async def test_resume_reader_rejects_mismatched_full_scope_before_progress_filter(field, value) -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    workflow = WorkflowBlueprint(name="reader-source", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    control = ControlPlane(service)
    parent = await _open(service, session.id)
    interaction = await _child(control, service, session.id, parent)
    corrupted = await service.get_session(session.id)
    corrupted.durable_interactions[interaction.id] = interaction.model_copy(update={field: value})
    await store.put(corrupted)
    before = await service.get_session(session.id)
    with pytest.raises(InvalidTransitionError, match="stored interaction assignment binding conflicts"):
        await service.find_resumable_interaction(session.id, "work", execution_id=parent.id)
    assert await service.get_session(session.id) == before
    with pytest.raises(EffectRequestError, match=r"assignment scope|parent/node binding"):
        await service.prepare_effect_request(
            session.id, interaction.turns[0].attempt_id, tool_call_id="corrupt-source-effect-466",
            tool_name="test.echo", round_no=1, arguments={"value": 466},
            effect_scope=EffectRequestScope(risk_class="local", side_effect_class="pure", idempotency_scope="test"),
        )
    assert await service.get_session(session.id) == before


@pytest.mark.asyncio
async def test_start_interaction_cannot_create_old_aborted_task_after_revision() -> None:
    service = SessionService(InMemorySessionStore())
    workflow = WorkflowBlueprint(name="legacy-start", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    old = await _open(service, session.id)
    await service.abort_node_execution(session.id, old.id, lease_token=None, reason="interrupted before child")
    revised = workflow.model_copy(update={"nodes": (workflow.nodes[0].model_copy(update={"role": "new-worker"}),)})
    await _revise(service, session.id, revised)
    before = await service.get_session(session.id)
    assert old.assignment_id is not None
    with pytest.raises(InvalidTransitionError, match="parent assignment binding conflicts"):
        await service.start_interaction(
            session.id, interaction_id=durable_interaction_id(session.id, "work", old.assignment_id),
            node_key="work", execution_id=old.id, interaction_kind="team", team_id="assignment-members",
            protocol_mode="team", topology="pipeline", member_ids=("worker",),
        )
    assert await service.get_session(session.id) == before


@pytest.mark.asyncio
async def test_legacy_history_lease_management_cannot_authorize_child_or_effect_for_new_task() -> None:
    service = SessionService(InMemorySessionStore())
    workflow = WorkflowBlueprint(name="legacy-manager", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config=_declared_member_config(),
    ),))
    session = await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    old = await _open(service, session.id)
    assert old.assignment_id is not None
    interaction = await service.start_interaction(
        session.id, interaction_id=durable_interaction_id(session.id, "work", old.assignment_id),
        node_key="work", execution_id=old.id, interaction_kind="team", team_id="assignment-members",
        protocol_mode="team", topology="pipeline", member_ids=("worker",),
    )
    await service.abort_node_execution(session.id, old.id, lease_token=None, reason="interrupted before child claim")
    revised = workflow.model_copy(update={"nodes": (workflow.nodes[0].model_copy(update={"role": "new-worker"}),)})
    await _revise(service, session.id, revised)
    current = await _open(service, session.id)
    granted = await service.grant_turn_lease(
        session.id, interaction_id=interaction.id, turn_index=0, agent_id="worker",
        owner="legacy-history-manager-463", lease_token="legacy-history-token-464",
    )
    await service.heartbeat_turn_lease(
        session.id, interaction_id=interaction.id, turn_index=0, lease_token="legacy-history-token-464",
    )
    await service.mark_interaction_resumed(session.id, interaction_id=interaction.id, recovered_from_turn_index=0)
    assert granted.turns[0].attempt_id is None and granted.turns[0].parent_execution_id is None
    managed = await service.get_session(session.id)
    assert managed.nodes["work"].assignment_id == current.assignment_id != old.assignment_id
    assert managed.durable_interactions[interaction.id].assignment_id == old.assignment_id
    before = managed.model_dump(mode="json")
    with pytest.raises(EffectRequestError, match="assignment"):
        await service.prepare_effect_request(
            session.id, old.id, tool_call_id="legacy-unauthorized-effect-465", tool_name="test.echo",
            round_no=1, arguments={"value": 465}, effect_scope=EffectRequestScope(
                risk_class="local", side_effect_class="pure", idempotency_scope="test",
            ),
        )
    with pytest.raises(RuntimeError, match="assignment address"):
        await ControlPlane(service).admit_child_execution(
            session.id, interaction_id=interaction.id, node_key="work", execution_id=current.id,
            interaction_kind="team", turn_index=0, actor_id="worker", request_payload={},
            team_id="assignment-members", protocol_mode="team", topology="pipeline", member_ids=("worker",),
            harness_id=current.harness_id, trace_id="current-child", lease_owner=current.id,
        )
    assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("request_id", "wrong-effect-id-469"), ("session_id", "wrong-effect-session-470")])
async def test_effect_lookup_key_does_not_replace_persisted_request_scope(field, value) -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    session = await service.create_session(_workflow(), orchestration=SessionOrchestration.DECLARED)
    parent = await _open(service, session.id)
    request = await service.prepare_effect_request(
        session.id, parent.id, tool_call_id="bound-effect-471", tool_name="test.echo", round_no=1,
        arguments={"value": 471}, effect_scope=EffectRequestScope(
            risk_class="local", side_effect_class="pure", idempotency_scope="test",
        ),
    )
    corrupted = await service.get_session(session.id)
    corrupted.effect_requests[request.request_id] = request.model_copy(update={field: value})
    await store.put(corrupted)
    before = await service.get_session(session.id)
    with pytest.raises(EffectRequestError, match="not found"):
        await service.prepare_effect_request(
            session.id, parent.id, request_id=request.request_id, tool_call_id=request.tool_call_id,
            tool_name=request.tool_name, round_no=1, arguments={"value": 471}, effect_scope=request.effect_scope,
        )
    with pytest.raises(EffectRequestError, match="not found"):
        await service.mark_effect_request_dispatched(
            session.id, request.request_id, execution_id=parent.id,
            tool_call_id=request.tool_call_id, intent_digest=request.intent_digest,
        )
    with pytest.raises(EffectRequestError, match="not found"):
        await service.get_effect_request(session.id, request.request_id)
    assert await service.get_session(session.id) == before
