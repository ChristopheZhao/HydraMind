"""Only the session main may acquire new autonomous coordination authority."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hydramind.control import (
    ControlPlane,
    DecisionRefusedError,
    EffectRequest,
    EffectRequestScope,
    ExecutionLeaseMode,
    GoalWorkflowProposal,
    InMemorySessionStore,
    NodeAttempt,
    NodeState,
    OrchestratorDecision,
    RuntimeSession,
    SessionOrchestration,
    ToolExecution,
    ToolExecutionStatus,
    WorkflowBlueprint,
    WorkflowRevision,
)
from hydramind.control.gate_contracts import canonical_contract_digest
from hydramind.control.interaction_state import (
    DurableInteraction,
    DurableTurn,
    durable_interaction_id,
)
from hydramind.control.states import EffectRequestStatus, NodeStatus, SessionStatus
from hydramind.control.workflow_contract import WorkflowAdmissionError, workflow_blueprint_digest
from hydramind.orchestration.planning_contracts import GoalSpec, PlanTaskSpec
from tests.goal_control import goal_execution_profile, goal_session_service
from tests.orchestration.plan001_wp0r_support import TEAM_AUTONOMOUS, hub_team


class RecordingStore(InMemorySessionStore):
    def __init__(self):
        super().__init__()
        self.puts = 0

    async def put(self, session):
        self.puts += 1
        return await super().put(session)


def _team_blueprint(*, autonomous=True):
    team = hub_team(TEAM_AUTONOMOUS)
    if not autonomous:
        from hydramind.mas import AggregationStrategy

        team = team.model_copy(update={"protocol": team.protocol.model_copy(update={
            "orchestration": "declared",
            "aggregation": AggregationStrategy.COLLECT,
        })})
    node = PlanTaskSpec(key="work", team=team, execution_mode="team").to_workflow_node()
    return WorkflowBlueprint(name="authority", nodes=(node,))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,autonomous_team", [
    (SessionOrchestration.DECLARED, True),
    (SessionOrchestration.AUTONOMOUS, True),
    (SessionOrchestration.AUTONOMOUS, False),
])
async def test_control_new_workflow_cannot_admit_a_second_coordinator(mode, autonomous_team):
    store = RecordingStore()
    service = goal_session_service(store)
    blueprint = _team_blueprint(autonomous=autonomous_team)
    with pytest.raises(WorkflowAdmissionError):
        if mode is SessionOrchestration.DECLARED:
            await service.create_session(blueprint, orchestration=mode)
        else:
            await service.create_goal_session(
                GoalWorkflowProposal(goal=GoalSpec(objective="one main").model_dump(mode="json"), blueprint=blueprint),
                orchestration=mode, effective_execution_profile=goal_execution_profile(),
            )
    assert store.puts == 0


async def _legacy_snapshot(*, running=True, interaction=False, turn=False, effect=None):
    """Load explicit pre-retirement state, never obtain a new legacy permission."""
    blueprint = _team_blueprint()
    assignment = "pre-retirement-assignment"
    parent = NodeAttempt(id="old-parent", node_key="work", assignment_id=assignment,
                         harness_id="authority-harness", lease_mode=ExecutionLeaseMode.LEASED,
                         trace_id="old-trace")
    session = RuntimeSession(
        id="pre-retirement", orchestration=SessionOrchestration.DECLARED,
        workflow_name=blueprint.name, workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        status=SessionStatus.RUNNING if running else SessionStatus.QUEUED,
        nodes={"work": NodeState(key="work", assignment_id=assignment,
             status=NodeStatus.RUNNING if running else NodeStatus.QUEUED,
             attempts=[parent] if running else [])},
    )
    iid = durable_interaction_id(session.id, "work", assignment)
    if interaction:
        team = hub_team(TEAM_AUTONOMOUS)
        state = DurableInteraction(id=iid, session_id=session.id, node_key="work",
            execution_id=parent.id, assignment_id=assignment, team_id=team.id,
            protocol_mode=team.protocol.mode.value, topology=team.protocol.topology.value,
            member_ids=tuple(member.id for member in team.members),
            turns=(DurableTurn(id="old-turn", interaction_id=iid, turn_index=0,
                   agent_id="orchestrator", parent_execution_id=parent.id,
                   attempt_id="old-child", harness_id=parent.harness_id,
                   trace_id="old-child-trace", request_digest="old-request"),) if turn else ())
        session.durable_interactions[iid] = state
    if effect is not None:
        scope = EffectRequestScope(risk_class="low", side_effect_class="read", idempotency_scope="task")
        request = EffectRequest(request_id="old-effect", session_id=session.id,
            node_key="work", execution_id=parent.id, assignment_id=assignment,
            tool_call_id="call-1", tool_name="test.read", trace_id=parent.trace_id,
            intent_digest="sha256:" + "a" * 64, effect_scope=scope,
            status=effect, redacted_projection={"arguments": {}})
        session.effect_requests[request.request_id] = request
        if effect is not EffectRequestStatus.PREPARED:
            parent.tool_executions.append(ToolExecution(effect_request_id=request.request_id,
                node_key="work", execution_id=parent.id, tool_call_id="call-1", tool_name="test.read",
                trace_id=request.trace_id, metadata={"intent_digest": request.intent_digest},
                status=ToolExecutionStatus.UNKNOWN if effect is EffectRequestStatus.UNKNOWN else ToolExecutionStatus.STARTED))
    store = RecordingStore()
    await store.put(session)
    return goal_session_service(store), store, session.id, iid


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["open", "start_node", "start_attempt", "node_lease"])
async def test_old_team_cannot_acquire_new_execution_before_first_write(entry):
    service, store, sid, _ = await _legacy_snapshot(running=entry == "node_lease")
    before = (await service.get_session(sid)).model_dump_json()
    with pytest.raises(WorkflowAdmissionError):
        if entry == "open":
            await ControlPlane(service).open_node_execution(sid, "work", harness_id="authority-harness", lease_mode=ExecutionLeaseMode.NO_LEASE)
        elif entry == "start_node":
            await service.start_node(sid, "work")
        elif entry == "start_attempt":
            await service.start_attempt(sid, "work", harness_id="authority-harness", lease_mode=ExecutionLeaseMode.NO_LEASE)
        else:
            await service.grant_execution_lease(sid, "work", "old-parent", owner="new-worker")
    assert (await service.get_session(sid)).model_dump_json() == before
    assert store.puts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["interaction", "new_child", "pending_child", "raw_turn_grant"])
async def test_old_team_cannot_acquire_new_interaction_or_child_work(entry):
    service, store, sid, iid = await _legacy_snapshot(interaction=entry in {"pending_child", "raw_turn_grant"}, turn=entry == "pending_child")
    before = (await service.get_session(sid)).model_dump_json()
    team = hub_team(TEAM_AUTONOMOUS)
    with pytest.raises(WorkflowAdmissionError):
        if entry == "interaction":
            await service.start_interaction(sid, interaction_id=iid, node_key="work", execution_id="old-parent",
                interaction_kind="team", team_id=team.id, protocol_mode="team", topology="broadcast",
                member_ids=tuple(member.id for member in team.members))
        elif entry == "raw_turn_grant":
            await service.grant_turn_lease(sid, interaction_id=iid, turn_index=0, agent_id="orchestrator", owner="new-worker")
        else:
            await service.admit_child_execution(sid, interaction_id=iid, node_key="work", execution_id="old-parent",
                interaction_kind="team", turn_index=0, actor_id="orchestrator", request_payload={"input": "new"},
                harness_id="authority-harness", trace_id="new-trace", lease_owner="new-worker",
                team_id=team.id, protocol_mode="team", topology="broadcast", member_ids=tuple(member.id for member in team.members))
    assert (await service.get_session(sid)).model_dump_json() == before
    assert store.puts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["prepare", "dispatch", "raw_started"])
async def test_old_live_claim_or_prepared_request_cannot_start_an_effect(entry):
    from hydramind.control.session_execution import record_tool_execution_started

    service, store, sid, _ = await _legacy_snapshot(effect=EffectRequestStatus.PREPARED)
    before = (await service.get_session(sid)).model_dump_json()
    with pytest.raises(WorkflowAdmissionError):
        if entry == "prepare":
            await service.prepare_effect_request(sid, "old-parent", tool_call_id="new-call", tool_name="test.read", round_no=0,
                arguments={}, effect_scope=EffectRequestScope(risk_class="low", side_effect_class="read", idempotency_scope="task"))
        elif entry == "dispatch":
            await service.mark_effect_request_dispatched(sid, "old-effect", execution_id="old-parent", tool_call_id="call-1", intent_digest="sha256:" + "a" * 64)
        else:
            record = await service.get_session(sid)
            record_tool_execution_started(record, "old-parent", effect_request_id="raw", tool_call_id="call-1", tool_name="test.read",
                round_no=0, arguments={}, trace_id="old-trace", metadata=None, now=datetime.now(UTC))
            assert record.model_dump_json() == before
    assert (await service.get_session(sid)).model_dump_json() == before
    assert store.puts == 1


@pytest.mark.asyncio
async def test_dispatched_old_effect_can_record_its_exact_historical_completion():
    service, store, sid, _ = await _legacy_snapshot(effect=EffectRequestStatus.DISPATCHED)
    completed = await service.complete_effect_request(sid, "old-effect", execution_id="old-parent", tool_call_id="call-1",
        intent_digest="sha256:" + "a" * 64, is_error=False, result_content="already executed")
    assert completed.status is EffectRequestStatus.SUCCEEDED
    assert completed.execution_id == "old-parent" and completed.assignment_id == "pre-retirement-assignment"
    final = await service.get_session(sid)
    assert len(final.effect_requests) == 1 and len(final.nodes["work"].attempts) == 1
    assert final.nodes["work"].latest_attempt().tool_executions[0].status.value == "succeeded"
    assert final.nodes["work"].latest_attempt().node_spec_snapshot is None
    assert store.puts == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("attack", ["unknown", "foreign_execution", "foreign_intent", "foreign_call"])
async def test_history_completion_never_relaxes_original_effect_binding(attack):
    service, store, sid, _ = await _legacy_snapshot(effect=EffectRequestStatus.UNKNOWN if attack == "unknown" else EffectRequestStatus.DISPATCHED)
    before = (await service.get_session(sid)).model_dump_json()
    from hydramind.control.effect_requests import EffectRequestError
    from hydramind.control.session_execution import ExecutionLeaseError
    with pytest.raises((EffectRequestError, ExecutionLeaseError)):
        await service.complete_effect_request(sid, "old-effect", execution_id="other" if attack == "foreign_execution" else "old-parent",
            tool_call_id="other" if attack == "foreign_call" else "call-1",
            intent_digest="sha256:" + ("b" if attack == "foreign_intent" else "a") * 64,
            is_error=False, result_content="must not become success")
    assert (await service.get_session(sid)).model_dump_json() == before and store.puts == 1


@pytest.mark.asyncio
async def test_declared_revision_cannot_install_an_autonomous_team():
    store = RecordingStore()
    service = goal_session_service(store)
    plain = WorkflowBlueprint(name="authority", nodes=(PlanTaskSpec(key="work").to_workflow_node(),))
    session = await service.create_session(plain, orchestration=SessionOrchestration.DECLARED)
    before = session.model_dump_json()
    with pytest.raises(WorkflowAdmissionError):
        await service.apply_workflow_revision(session.id, WorkflowRevision(expected_base_digest=session.workflow_digest, revised_blueprint=_team_blueprint()))
    assert (await service.get_session(session.id)).model_dump_json() == before and store.puts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("autonomous_team", [True, False])
async def test_main_revision_refuses_nested_team_and_only_consumes_reserved_round(autonomous_team):
    store = RecordingStore()
    service = goal_session_service(store)
    goal = GoalSpec(objective="one main").model_dump(mode="json")
    plain = WorkflowBlueprint(name="authority", nodes=(PlanTaskSpec(key="work").to_workflow_node(),))
    session = await service.create_goal_session(GoalWorkflowProposal(goal=goal, blueprint=plain),
        orchestration=SessionOrchestration.AUTONOMOUS, effective_execution_profile=goal_execution_profile())
    await service.mark_session_running(session.id)
    session = await service.reserve_decision_round(session.id)
    before = session.model_dump_json()
    puts = store.puts
    with pytest.raises(DecisionRefusedError):
        await service.commit_orchestrator_decision(session.id, OrchestratorDecision(round=session.decision_rounds_used,
            trigger="ready_set_empty", expected_base_digest=session.workflow_digest, delta_digest=canonical_contract_digest({"team": autonomous_team}),
            revision=GoalWorkflowProposal(goal=goal, blueprint=_team_blueprint(autonomous=autonomous_team))))
    final = await service.get_session(session.id)
    assert final.model_dump_json() == before and store.puts == puts
    assert final.decision_rounds_used == 2 and len(final.decisions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("retired", [True, False])
async def test_direct_team_executor_never_constructs_a_hub_or_invokes_a_provider(retired):
    from hydramind.harness import ModelHint
    from hydramind.orchestration.agent import OrchestratorAgent
    from hydramind.orchestration.collaboration_contracts import CollaborationExecutionRequest
    from hydramind.orchestration.collaboration_team import NativeTeamExecutor
    from hydramind.testing import MockProvider

    if retired:
        service, store, sid, _ = await _legacy_snapshot()
    else:
        store = RecordingStore()
        service = goal_session_service(store)
        plain = WorkflowBlueprint(name="authority", nodes=(PlanTaskSpec(key="work").to_workflow_node(),))
        session = await service.create_session(plain, orchestration=SessionOrchestration.DECLARED)
        sid = session.id
    session = await service.get_session(sid)
    provider = MockProvider()
    agent = OrchestratorAgent(provider, ControlPlane(service), session.workflow_blueprint)
    events = []

    async def record(*args, **kwargs):
        events.append((args, kwargs))

    executor = NativeTeamExecutor(execution=agent._execution, model_hint=ModelHint.BALANCED, emit_trace=record)
    request = CollaborationExecutionRequest(session_id=sid, node_key="work", execution_id="old-parent",
        assignment_id=session.nodes["work"].assignment_id, trace_id="old-trace", messages=[], system="do not run",
        tools=None, agent_role="orchestrator", node_config=_team_blueprint().node_spec("work").config,
        harness_id="authority-harness", child_harness=agent._execution_harness)
    before = session.model_dump_json()
    puts = store.puts
    with pytest.raises(WorkflowAdmissionError if retired else RuntimeError):
        await executor.invoke(request)
    assert events == [] and provider.invocations == []
    assert (await service.get_session(sid)).model_dump_json() == before and store.puts == puts


@pytest.mark.asyncio
@pytest.mark.parametrize("attack", [
    "missing_ledger", "ambiguous_ledger", "wrong_node", "wrong_assignment", "wrong_trace",
    "wrong_round", "wrong_name", "wrong_intent", "wrong_execution", "wrong_status",
])
async def test_historical_callback_requires_unique_exact_original_ledger_without_snapshot(attack):
    from hydramind.control.effect_requests import EffectRequestError

    service, store, sid, _ = await _legacy_snapshot(effect=EffectRequestStatus.DISPATCHED)
    original = store._sessions[sid].nodes["work"].latest_attempt()
    assert original.node_spec_snapshot is None
    tool = original.tool_executions[0]
    if attack == "missing_ledger":
        original.tool_executions.clear()
    elif attack == "ambiguous_ledger":
        original.tool_executions.append(tool.model_copy(deep=True))
    elif attack == "wrong_assignment":
        original.assignment_id = "different-original-task"
    elif attack == "wrong_intent":
        tool.metadata["intent_digest"] = "sha256:" + "b" * 64
    elif attack == "wrong_status":
        tool.status = ToolExecutionStatus.UNKNOWN
    else:
        field, value = {
            "wrong_node": ("node_key", "foreign-node"),
            "wrong_trace": ("trace_id", "foreign-trace"),
            "wrong_round": ("round_no", 7),
            "wrong_name": ("tool_name", "other.tool"),
            "wrong_execution": ("execution_id", "foreign-execution"),
        }[attack]
        setattr(tool, field, value)
    before = (await service.get_session(sid)).model_dump_json()
    with pytest.raises(EffectRequestError):
        await service.complete_effect_request(sid, "old-effect", execution_id="old-parent", tool_call_id="call-1",
                                              intent_digest="sha256:" + "a" * 64,
                                              is_error=False, result_content="must not be admitted")
    assert (await service.get_session(sid)).model_dump_json() == before
    assert store.puts == 1


@pytest.mark.asyncio
async def test_explicit_closed_legacy_read_preserves_original_scope_without_snapshot():
    from hydramind.control.effect_requests import effect_intent_digest

    service, store, sid, _ = await _legacy_snapshot(effect=EffectRequestStatus.DISPATCHED)
    record = store._sessions[sid]
    request = record.effect_requests["old-effect"]
    request.intent_digest = effect_intent_digest(request.tool_name, {}, request.effect_scope)
    owner = record.nodes["work"].latest_attempt()
    owner.tool_executions[0].metadata["intent_digest"] = request.intent_digest
    assert owner.node_spec_snapshot is None
    before = record.model_dump_json()
    read = await service.prepare_effect_request(
        sid, "old-parent", request_id=request.request_id, tool_call_id="redelivery", tool_name=request.tool_name,
        round_no=3, arguments={}, effect_scope=request.effect_scope,
    )
    assert read.status is EffectRequestStatus.DISPATCHED
    assert read.execution_id == "old-parent"
    assert (await service.get_session(sid)).model_dump_json() == before
    assert store.puts == 1
