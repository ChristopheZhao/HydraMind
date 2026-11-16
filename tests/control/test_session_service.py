"""SessionService unit tests — single-writer state machine over InMemoryStore."""

from __future__ import annotations

import pytest

import hydramind.control as control_api
import hydramind.control.session_execution as session_execution_module
import hydramind.control.session_gates as session_gates_module
import hydramind.control.session_lifecycle as session_lifecycle_module
import hydramind.control.session_node_lifecycle as session_node_lifecycle_module
import hydramind.control.session_observability as session_observability_module
import hydramind.control.session_persistence as session_persistence_module
import hydramind.control.session_service as session_service_module
import hydramind.control.session_workflow as session_workflow_module
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    AttemptStatus,
    ControlPlane,
    DecisionRefusedError,
    EffectRequestScope,
    ExecutionEpisodeOutcome,
    ExecutionLeaseError,
    ExecutionLeaseMode,
    FailureCategory,
    GatePolicyMode,
    GoalWorkflowProposal,
    HumanDecision,
    InMemorySessionStore,
    InteractionLogEventKind,
    InteractionLogRecord,
    NodeGatePolicy,
    NodeResolution,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    SessionStoreConflictError,
    SessionTransitionKind,
    SessionTransitionProposal,
    SqliteSessionStore,
    ToolExecutionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
)
from hydramind.control.session_service import (
    InvalidTransitionError,
    NodeNotFoundError,
    SessionNotFoundError,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.gating import GateContract, GateRegistry
from hydramind.observability import Emitter, ListObserver
from tests.gate_facts import FixedFactEvaluator
from tests.goal_control import goal_execution_profile, goal_session_service


def test_session_execution_bookkeeping_boundary_is_internal() -> None:
    assert ExecutionLeaseError is session_execution_module.ExecutionLeaseError
    assert not hasattr(SessionService, "_find_attempt_by_id")
    assert not hasattr(SessionService, "_find_tool_execution")
    assert not hasattr(SessionService, "_assert_execution_lease")
    assert not hasattr(SessionService, "_clear_execution_lease")
    assert not hasattr(SessionService, "_clear_session_execution_leases")
    assert not hasattr(SessionService, "record_tool_execution_started")
    assert not hasattr(SessionService, "record_tool_execution_completed")

    assert hasattr(session_execution_module, "record_tool_execution_started")
    assert hasattr(session_execution_module, "grant_execution_lease")
    assert "session_execution" not in control_api.__all__


def test_session_workflow_and_gate_boundaries_are_internal() -> None:
    assert session_service_module.GateNotFoundError is session_gates_module.GateNotFoundError
    assert not hasattr(SessionService, "_find_gate")
    assert not hasattr(SessionService, "_mark_node_stale_for_revision")
    assert not hasattr(SessionService, "_requeue_node_for_revision")
    assert not hasattr(session_service_module, "_validate_blueprint")
    assert not hasattr(session_service_module, "_descendant_keys")

    assert hasattr(session_workflow_module, "apply_workflow_revision")
    assert not hasattr(session_workflow_module, "validate_blueprint")
    assert hasattr(session_gates_module, "record_gate")
    assert not hasattr(session_gates_module, "apply_gate_decision")
    assert "session_workflow" not in control_api.__all__
    assert "session_gates" not in control_api.__all__


def test_session_node_lifecycle_boundary_is_internal() -> None:
    assert hasattr(session_node_lifecycle_module, "complete_running_attempt")
    assert hasattr(session_node_lifecycle_module, "fail_running_attempt")
    assert hasattr(session_node_lifecycle_module, "abort_and_requeue_node")
    assert hasattr(
        session_node_lifecycle_module,
        "recover_expired_node_execution_leases",
    )
    assert "session_node_lifecycle" not in control_api.__all__


def test_session_lifecycle_boundary_is_internal() -> None:
    assert hasattr(session_lifecycle_module, "create_runtime_session")
    assert hasattr(session_lifecycle_module, "transition_session")
    assert hasattr(session_lifecycle_module, "update_session_metadata")
    assert not hasattr(session_lifecycle_module, "add_workflow_nodes")
    assert not hasattr(session_lifecycle_module, "session_correlation")
    assert not hasattr(session_service_module, "_session_correlation")
    assert "session_lifecycle" not in control_api.__all__


def test_session_observability_boundary_is_internal() -> None:
    assert hasattr(session_observability_module, "SessionEventEmitter")
    assert hasattr(session_observability_module, "session_correlation")
    assert hasattr(session_observability_module, "node_correlation")
    assert hasattr(session_observability_module, "node_execution_completed_detail")
    assert hasattr(session_observability_module, "execution_lease_detail")
    assert hasattr(session_observability_module, "decision_detail")
    assert not hasattr(session_observability_module, "gate_decision_detail")
    assert not hasattr(SessionService, "_emit")
    assert not hasattr(SessionService, "_node_correlation")
    assert "session_observability" not in control_api.__all__


def test_session_interaction_log_boundary_is_internal() -> None:
    import hydramind.control.session_interactions as session_interactions_module

    assert hasattr(session_interactions_module, "append_interaction_log")
    assert "session_interactions" not in control_api.__all__


def test_session_persistence_boundary_is_internal() -> None:
    assert hasattr(session_persistence_module, "SessionRepository")
    assert not hasattr(SessionService, "_store")
    assert "session_persistence" not in control_api.__all__


def _blueprint(
    gate_policy: NodeGatePolicy = BUILTIN_NO_GATE_POLICY,
) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="demo",
        nodes=(
            WorkflowNodeSpec(
                key="plan",
                role="planner",
                gate_policy=gate_policy,
            ),
            WorkflowNodeSpec(
                key="write",
                role="writer",
                requires=("plan",),
                gate_policy=gate_policy,
            ),
        ),
    )


def _manual_review_registry() -> GateRegistry:
    return GateRegistry(
        [FixedFactEvaluator(GateContract(ref="test.gate.manual-review"))],
        profile_ref="test.gate-profile.manual-review",
    )


def _policy_for(registry: GateRegistry) -> NodeGatePolicy:
    profile = registry.profile
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=profile.ref,
        profile_version=profile.version,
        profile_digest=profile.digest,
    )


def _no_gate_control(service: SessionService) -> ControlPlane:
    registry = GateRegistry(
        (),
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    )
    return ControlPlane(service, gate_fn=registry.to_gate_fn())


async def _commit_node(
    service: SessionService,
    session_id: str,
    node_key: str,
    *,
    output: dict | None = None,
    failure: str | None = None,
) -> None:
    plane = _no_gate_control(service)
    node = await service.get_node(session_id, node_key)
    execution = node.latest_attempt()
    if execution is None:
        execution = await plane.open_node_execution(
            session_id,
            node_key,
            harness_id="session-service-test-harness",
            lease_mode=ExecutionLeaseMode.NO_LEASE,
            trace_id=f"trace-{node_key}",
        )
    trace_id = execution.trace_id or f"trace-{node_key}"
    report = AgentReport(
        node_key=node_key,
        agent_id=(await service.get_session(session_id)).workflow_blueprint.node_spec(node_key).role,
        harness_id=execution.harness_id,
        execution_id=execution.id,
        trace_id=trace_id,
        lease_token=execution.lease_token,
        output=output or {},
        error=failure,
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key=node_key,
        execution_id=execution.id,
        trace_id=trace_id,
        harness_id=execution.harness_id,
        lease_token=execution.lease_token,
        report=report,
        failure=FailureCategory.UNKNOWN if failure else FailureCategory.NONE,
        proposed_transitions=(
            ProposedStateTransition(
                node_key=node_key,
                kind=(
                    ProposedTransitionKind.FAIL
                    if failure
                    else ProposedTransitionKind.COMPLETE
                ),
                reason=failure or "",
            ),
        ),
    )
    await plane.consume_execution_outcome(session_id, outcome)


def _manual_gate_outcome(
    *,
    session_id: str,
    node_key: str,
    execution_id: str,
    trace_id: str,
):
    report = AgentReport(
        node_key=node_key,
        agent_id="planner",
        harness_id="session-service-test-harness",
        execution_id=execution_id,
        trace_id=trace_id,
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key=node_key,
        execution_id=execution_id,
        trace_id=trace_id,
        harness_id="session-service-test-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key=node_key,
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    return outcome


@pytest.fixture
async def service() -> SessionService:
    return SessionService(InMemorySessionStore())


@pytest.mark.asyncio
async def test_create_session_seeds_all_nodes(service: SessionService) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    assert session.status is SessionStatus.QUEUED
    assert set(session.nodes) == {"plan", "write"}
    assert all(n.status is NodeStatus.QUEUED for n in session.nodes.values())


@pytest.mark.asyncio
async def test_session_lifecycle_happy_path(service: SessionService) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    sid = session.id
    await _commit_node(service, sid, "plan", output={"outline": "..."})
    s = await service.get_session(sid)
    assert s.nodes["plan"].status is NodeStatus.COMPLETED
    assert s.nodes["plan"].attempts[-1].status is AttemptStatus.SUCCEEDED
    assert s.nodes["plan"].attempts[-1].output == {"outline": "..."}


@pytest.mark.asyncio
async def test_invalid_session_transition_raises(service: SessionService) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(InvalidTransitionError):
        await service.validate_session_transition(
            session.id,
            SessionTransitionProposal(
                session_id=session.id,
                kind=SessionTransitionKind.COMPLETE,
                workflow_version=session.workflow_version,
                workflow_digest=session.workflow_digest,
                committed_nodes=(),
                result_nodes=(),
            ),
        )


@pytest.mark.asyncio
async def test_unknown_session_raises(service: SessionService) -> None:
    with pytest.raises(SessionNotFoundError):
        await service.get_session("sess-does-not-exist")


@pytest.mark.asyncio
async def test_unknown_node_raises(service: SessionService) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(NodeNotFoundError):
        await service.start_node(session.id, "nonexistent")


@pytest.mark.asyncio
async def test_gate_recorded_and_decision_revises(service: SessionService) -> None:
    registry = _manual_review_registry()
    session = await service.create_session(_blueprint(_policy_for(registry)), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())
    execution = await plane.open_node_execution(
        session.id,
        "plan",
        harness_id="session-service-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-manual-gate",
    )
    outcome = _manual_gate_outcome(
        session_id=session.id,
        node_key="plan",
        execution_id=execution.id,
        trace_id="trace-manual-gate",
    )
    pending = await plane.consume_execution_outcome(session.id, outcome)
    assert pending.gate is not None
    await plane.submit_decision(
        session.id,
        HumanDecision(
            gate_id=pending.gate.id,
            resolution=NodeResolution.REDO,
            actor="reviewer",
        ),
    )
    node = await service.get_node(session.id, "plan")
    assert node.status is NodeStatus.QUEUED
    fact = (await service.get_session(session.id)).decisions[-1]
    assert (fact.gate_id, fact.resolution, fact.actor) == (
        node.gates[-1].id,
        NodeResolution.REDO,
        "reviewer",
    )


@pytest.mark.asyncio
async def test_fail_node_marks_attempt_failed(service: SessionService) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await _commit_node(service, session.id, "plan", failure="boom")
    node = await service.get_node(session.id, "plan")
    assert node.status is NodeStatus.FAILED
    assert node.attempts[-1].status is AttemptStatus.FAILED
    assert node.attempts[-1].error == "boom"


@pytest.mark.asyncio
async def test_execution_lease_grant_heartbeat_release(
    service: SessionService,
) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "plan")
    execution = await service.start_node_execution(
        session.id,
        "plan",
        harness_id="session-service-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-plan",
    )

    leased = await service.grant_execution_lease(
        session.id,
        "plan",
        execution.id,
        owner="worker-1",
        ttl_seconds=1,
        lease_token="lease-1",
    )
    assert leased.lease_token == "lease-1"
    assert leased.lease_owner == "worker-1"
    assert leased.last_heartbeat_at is not None
    assert leased.lease_expires_at is not None
    assert service.is_execution_lease_live(leased)

    await service.assert_execution_lease(session.id, execution.id, "lease-1")
    heartbeat = await service.heartbeat_execution_lease(
        session.id,
        execution.id,
        lease_token="lease-1",
        ttl_seconds=60,
    )
    assert heartbeat.lease_expires_at is not None
    assert leased.lease_expires_at is not None
    assert heartbeat.lease_expires_at > leased.lease_expires_at

    released = await service.release_execution_lease(
        session.id,
        execution.id,
        lease_token="lease-1",
    )
    assert released.lease_token is None
    assert released.lease_owner is None
    assert released.last_heartbeat_at is None
    assert released.lease_expires_at is None


@pytest.mark.asyncio
async def test_execution_lease_fails_closed_and_clears_on_completion(
    service: SessionService,
) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "plan")
    execution = await service.start_node_execution(
        session.id,
        "plan",
        harness_id="session-service-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-plan",
    )

    with pytest.raises(ExecutionLeaseError, match="owner"):
        await service.grant_execution_lease(
            session.id,
            "plan",
            execution.id,
            owner="",
        )

    await service.grant_execution_lease(
        session.id,
        "plan",
        execution.id,
        owner="worker-1",
        lease_token="lease-1",
    )
    with pytest.raises(ExecutionLeaseError, match="mismatch"):
        await service.assert_execution_lease(session.id, execution.id, "wrong")

    await _commit_node(service, session.id, "plan", output={"ok": True})
    node = await service.get_node(session.id, "plan")
    completed = node.latest_attempt()
    assert completed is not None
    assert completed.status is AttemptStatus.SUCCEEDED
    assert completed.lease_token is None
    assert completed.lease_owner is None

    with pytest.raises(ExecutionLeaseError, match="active lease"):
        await service.assert_execution_lease(session.id, execution.id, "lease-1")


@pytest.mark.asyncio
async def test_effect_request_projects_linked_tool_execution_ledger(
    service: SessionService,
) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "plan")
    execution = await service.start_node_execution(
        session.id,
        "plan",
        harness_id="session-service-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-tool",
    )

    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="search.web",
        round_no=1,
        arguments={"query": "HydraMind", "api_key": "secret"},
        trace_id="trace-tool",
        effect_scope=EffectRequestScope(
            risk_class="external_call",
            side_effect_class="external_request",
            idempotency_scope="external_provider",
        ),
    )
    await service.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        metadata={"execution_mode": "subagent", "subagent_id": "child-1"},
    )
    completed = await service.complete_effect_request(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        is_error=False,
        result_content='{"ok": true}',
        result_preview={"content_preview": "ok", "content_json": True},
        content_length=128,
    )

    stored = await service.get_session(session.id)
    ledger = stored.nodes["plan"].latest_attempt().tool_executions
    assert len(ledger) == 1
    record = ledger[0]
    assert completed.status.value == "succeeded"
    assert record.status is ToolExecutionStatus.SUCCEEDED
    assert record.effect_request_id == request.request_id
    assert record.tool_call_id == "call-1"
    assert record.tool_name == "search.web"
    assert record.round_no == 1
    assert record.metadata == {
        "execution_mode": "subagent",
        "subagent_id": "child-1",
        "intent_digest": request.intent_digest,
    }
    assert record.trace_id == "trace-tool"
    assert record.execution_id == execution.id
    assert record.arguments["api_key"] == "<redacted>"
    assert record.result_preview["content_preview"] == "ok"
    assert record.content_length == 128
    assert record.finished_at is not None


@pytest.mark.asyncio
async def test_control_plane_records_interaction_log_persistently(tmp_path) -> None:
    store_path = tmp_path / "sessions.sqlite"
    service = SessionService(SqliteSessionStore(store_path))
    control = ControlPlane(service)
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    record = InteractionLogRecord(
        session_id=session.id,
        node_key="plan",
        execution_id="exec-1",
        trace_id="trace-1",
        interaction_id="interaction-exec-1",
        team_id="team-1",
        workspace_id="workspace-1",
        event_kind=InteractionLogEventKind.INTERACTION_STARTED,
        detail={"member_ids": ["writer"]},
    )

    await control.record_interaction_event(record)
    await control.record_interaction_event(
        record.model_copy(
            update={
                "event_kind": InteractionLogEventKind.INTERACTION_COMPLETED,
                "id": "interaction-log-complete",
            }
        )
    )

    reloaded = await SessionService(SqliteSessionStore(store_path)).get_session(
        session.id
    )
    entries = reloaded.metadata["interaction_log"]["entries"]
    assert [entry["event_kind"] for entry in entries] == [
        "interaction_started",
        "interaction_completed",
    ]
    assert entries[0]["session_id"] == session.id
    assert entries[0]["node_key"] == "plan"
    assert entries[0]["execution_id"] == "exec-1"
    assert entries[0]["trace_id"] == "trace-1"
    assert entries[0]["interaction_id"] == "interaction-exec-1"
    assert entries[0]["team_id"] == "team-1"
    assert entries[0]["workspace_id"] == "workspace-1"
    assert entries[0]["detail"] == {"member_ids": ["writer"]}


@pytest.mark.asyncio
async def test_interaction_log_rejects_session_id_mismatch(
    service: SessionService,
) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    record = InteractionLogRecord(
        session_id="sess-other",
        node_key="plan",
        execution_id="exec-1",
        interaction_id="interaction-exec-1",
        team_id="team-1",
        event_kind=InteractionLogEventKind.INTERACTION_STARTED,
    )

    with pytest.raises(ValueError, match="does not match"):
        await service.record_interaction_event(session.id, record)


@pytest.mark.asyncio
async def test_store_returns_deep_copies(service: SessionService) -> None:
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    assert session.version == 1
    s1 = await service.get_session(session.id)
    s2 = await service.get_session(session.id)
    assert s1 is not s2
    s1.nodes["plan"].status = NodeStatus.RUNNING
    s3 = await service.get_session(session.id)
    assert s3.nodes["plan"].status is NodeStatus.QUEUED


@pytest.mark.asyncio
async def test_in_memory_store_rejects_stale_session_versions() -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    created = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    first = await store.get(created.id)
    second = await store.get(created.id)
    assert first is not None
    assert second is not None
    assert first.version == second.version == 1

    first.metadata["writer"] = "first"
    await store.put(first)
    assert first.version == 2

    second.metadata["writer"] = "second"
    with pytest.raises(SessionStoreConflictError, match="version conflict"):
        await store.put(second)

    latest = await store.get(created.id)
    assert latest is not None
    assert latest.version == 2
    assert latest.metadata["writer"] == "first"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reserved_key", ["goal", "execution_plan", "goal_plan_annotations"]
)
async def test_update_session_metadata_rejects_reserved_projection_without_pollution(
    service: SessionService,
    reserved_key: str,
) -> None:
    session = await service.create_session(
        WorkflowBlueprint(
            name="goal-session",
            nodes=(WorkflowNodeSpec(key="work", role="writer"),),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(ValueError, match="reserved"):
        await service.update_session_metadata(
            session.id,
            {reserved_key: {"tampered": True}},
        )

    after = (await service.get_session(session.id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "revision_metadata",
    [
        {
            "goal": {"objective": "tampered"},
            "execution_plan": {"goal": {"objective": "tampered"}},
        },
        {
            "goal": {"objective": "original"},
            "execution_plan": {"goal": {"objective": "tampered"}},
        },
    ],
)
async def test_workflow_revision_rejects_reserved_metadata_without_pollution(
    service: SessionService,
    revision_metadata: dict[str, object],
) -> None:
    blueprint = WorkflowBlueprint(
        name="goal-session",
        nodes=(WorkflowNodeSpec(key="work", role="writer"),),
    )
    session = await service.create_session(blueprint, orchestration=SessionOrchestration.DECLARED)
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(ValueError, match="reserved"):
        await service.apply_workflow_revision(
            session.id,
            WorkflowRevision(
                expected_base_digest=session.workflow_digest,
                revised_blueprint=blueprint,
                reason="attempt goal tampering",
                metadata=revision_metadata,
            ),
        )

    after = (await service.get_session(session.id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
async def test_create_session_rejects_cycle_without_persisting_or_emitting() -> None:
    store = InMemorySessionStore()
    observer = ListObserver()
    service = SessionService(store, emitter=Emitter([observer]))
    cyclic = WorkflowBlueprint(
        name="cyclic",
        nodes=(
            WorkflowNodeSpec(key="a", role="worker", requires=("b",)),
            WorkflowNodeSpec(key="b", role="worker", requires=("a",)),
        ),
    )

    with pytest.raises(WorkflowAdmissionError, match="cycle"):
        await service.create_session(cyclic, orchestration=SessionOrchestration.DECLARED)

    assert await store.all_ids() == []
    assert observer.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reserved_key", ["goal", "execution_plan", "goal_plan_annotations"]
)
async def test_generic_create_rejects_goal_projection_metadata_without_pollution(
    reserved_key: str,
) -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    blueprint = WorkflowBlueprint(
        name="generic",
        nodes=(WorkflowNodeSpec(key="work", role="writer"),),
    )

    with pytest.raises(ValueError, match="reserved"):
        await service.create_session(
            blueprint,
            metadata={reserved_key: {"untrusted": True}},
            orchestration=SessionOrchestration.DECLARED,
        )

    assert await store.all_ids() == []


@pytest.mark.asyncio
async def test_goal_revision_rejects_goal_change_without_pollution() -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    proposal = _goal_proposal_variant("valid")
    session = await _goal_session_with_reserved_round(service, proposal)
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(DecisionRefusedError, match="cannot change"):
        await service.commit_orchestrator_decision(
            session.id,
            _revision_decision(
                session,
                proposal.model_copy(
                    update={
                        "goal": {
                            "objective": "tampered",
                            "available_tools": ["safe.tool"],
                        }
                    }
                ),
            ),
        )

    assert (await service.get_session(session.id)).model_dump(mode="json") == before

async def _goal_session_with_reserved_round(
    service: SessionService,
    proposal: GoalWorkflowProposal,
) -> RuntimeSession:
    """A running autonomous session with one decision round reserved."""

    session = await service.create_goal_session(
        proposal,
        effective_execution_profile=goal_execution_profile(),
        orchestration=SessionOrchestration.AUTONOMOUS,
    )
    await service.mark_session_running(session.id)
    return await service.reserve_decision_round(session.id)


def _revision_decision(
    session: RuntimeSession,
    proposal: GoalWorkflowProposal,
) -> OrchestratorDecision:
    return OrchestratorDecision(
        round=session.decision_rounds_used,
        trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
        expected_base_digest=session.workflow_digest,
        delta_digest="sha256:" + "d" * 64,
        revision=proposal,
    )


def _goal_proposal_variant(kind: str) -> GoalWorkflowProposal:
    goal = {"objective": "Use only safe tools", "available_tools": ["safe.tool"]}
    blueprint = WorkflowBlueprint(
        name="goal-admission",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"tools": ["safe.tool"], "execution_mode": "direct"},
            ),
        ),
    )
    annotations: dict[str, object] = {"rationale": "safe", "metadata": {}}
    if kind == "empty-goal":
        goal = {}
    elif kind == "invalid-rationale":
        annotations["rationale"] = 1
    elif kind == "evil-tool":
        blueprint = blueprint.model_copy(
            update={
                "nodes": (
                    WorkflowNodeSpec(
                        key="work",
                        role="writer",
                        gate_policy=BUILTIN_NO_GATE_POLICY,
                        config={
                            "tools": ["evil.tool"],
                            "execution_mode": "direct",
                        },
                    ),
                )
            }
        )
    return GoalWorkflowProposal(
        goal=goal,
        blueprint=blueprint,
        plan_annotations=annotations,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("empty-goal", "objective"),
        ("invalid-rationale", "rationale annotation must be a string"),
        ("evil-tool", "undeclared tool"),
    ],
)
async def test_goal_create_rejects_invalid_proposal_without_pollution(
    kind: str,
    error: str,
) -> None:
    store = InMemorySessionStore()
    observer = ListObserver()
    service = goal_session_service(store, emitter=Emitter([observer]))

    with pytest.raises(WorkflowAdmissionError, match=error):
        await service.create_goal_session(
            _goal_proposal_variant(kind),
            effective_execution_profile=goal_execution_profile(),
            orchestration=SessionOrchestration.AUTONOMOUS,
        )

    assert await store.all_ids() == []
    assert observer.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("empty-goal", "objective"),
        ("invalid-rationale", "rationale annotation must be a string"),
        ("evil-tool", "undeclared tool"),
    ],
)
async def test_goal_revision_rejects_invalid_proposal_without_pollution(
    kind: str,
    error: str,
) -> None:
    store = InMemorySessionStore()
    observer = ListObserver()
    service = goal_session_service(store, emitter=Emitter([observer]))
    session = await _goal_session_with_reserved_round(
        service, _goal_proposal_variant("valid")
    )
    before = (await service.get_session(session.id)).model_dump(mode="json")
    events_before = list(observer.events)

    with pytest.raises(DecisionRefusedError, match=error):
        await service.commit_orchestrator_decision(
            session.id,
            _revision_decision(session, _goal_proposal_variant(kind)),
        )

    assert (await service.get_session(session.id)).model_dump(mode="json") == before
    assert observer.events == events_before


@pytest.mark.asyncio
async def test_goal_revision_admission_defect_propagates_unrewritten() -> None:
    store = InMemorySessionStore()
    admitted = goal_session_service(store)
    session = await _goal_session_with_reserved_round(
        admitted, _goal_proposal_variant("valid")
    )
    before = (await admitted.get_session(session.id)).model_dump(mode="json")

    def defective_admission(_proposal: GoalWorkflowProposal) -> None:
        raise ValueError("defect inside admission code")

    service = SessionService(store, goal_workflow_admission=defective_admission)
    with pytest.raises(ValueError, match="defect inside admission code") as raised:
        await service.commit_orchestrator_decision(
            session.id,
            _revision_decision(session, _goal_proposal_variant("valid")),
        )

    assert raised.type is ValueError
    assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_goal_operations_require_explicit_admission_without_pollution() -> None:
    store = InMemorySessionStore()
    generic_service = SessionService(store)
    proposal = _goal_proposal_variant("valid")

    with pytest.raises(ValueError, match="admission is not configured"):
        await generic_service.create_goal_session(
            proposal,
            effective_execution_profile=goal_execution_profile(),
            orchestration=SessionOrchestration.AUTONOMOUS,
        )
    assert await store.all_ids() == []

    admitted_service = goal_session_service(store)
    session = await _goal_session_with_reserved_round(admitted_service, proposal)
    before = (await admitted_service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(ValueError, match="admission is not configured"):
        await generic_service.commit_orchestrator_decision(
            session.id,
            _revision_decision(session, proposal),
        )

    assert (await admitted_service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_workflow_revision_rejects_fake_base_without_pollution(
    service: SessionService,
) -> None:
    current = WorkflowBlueprint(
        name="dynamic",
        nodes=(WorkflowNodeSpec(key="research", role="researcher"),),
    )
    session = await service.create_session(current, orchestration=SessionOrchestration.DECLARED)
    before = (await service.get_session(session.id)).model_dump(mode="json")
    revised = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(key="research", role="researcher"),
            WorkflowNodeSpec(key="write", role="writer", requires=("research",)),
        ),
    )

    with pytest.raises(ValueError, match="base"):
        await service.apply_workflow_revision(
            session.id,
            WorkflowRevision(
                expected_base_digest="fake-base-digest",
                revised_blueprint=revised,
                reason="untrusted fake base",
            ),
        )

    after = (await service.get_session(session.id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
async def test_apply_workflow_revision_requeues_changed_node_and_downstream(
    service: SessionService,
) -> None:
    current = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(
                key="research",
                role="researcher",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="write",
                role="writer",
                requires=("research",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="review",
                role="reviewer",
                requires=("write",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )
    session = await service.create_session(current, orchestration=SessionOrchestration.DECLARED)
    await _commit_node(service, session.id, "research", output={"v": 1})
    await _commit_node(service, session.id, "write", output={"draft": 1})

    revised = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(
                key="research",
                role="researcher",
                description="v2",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="write",
                role="writer",
                requires=("research",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="review",
                role="reviewer",
                requires=("write",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )
    updated = await service.apply_workflow_revision(
        session.id,
        WorkflowRevision(
            expected_base_digest=session.workflow_digest,
            revised_blueprint=revised,
            reason="research contract changed",
            metadata={"plan_note": "version 2"},
        ),
    )

    assert updated.nodes["research"].status is NodeStatus.QUEUED
    assert updated.nodes["write"].status is NodeStatus.QUEUED
    assert updated.nodes["review"].status is NodeStatus.QUEUED
    assert updated.nodes["research"].attempts[-1].output == {"v": 1}
    assert updated.metadata["plan_note"] == "version 2"
    assert updated.metadata["workflow_revisions"][-1]["changed_node_keys"] == ["research"]
    assert updated.metadata["workflow_revisions"][-1]["requeued_node_keys"] == [
        "research",
        "review",
        "write",
    ]


@pytest.mark.asyncio
async def test_apply_workflow_revision_marks_removed_node_stale(
    service: SessionService,
) -> None:
    current = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(
                key="research",
                role="researcher",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="write",
                role="writer",
                requires=("research",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )
    session = await service.create_session(current, orchestration=SessionOrchestration.DECLARED)
    await _commit_node(service, session.id, "research", output={"facts": "old"})

    revised = WorkflowBlueprint(
        name="dynamic",
        nodes=(WorkflowNodeSpec(key="write", role="writer"),),
    )
    updated = await service.apply_workflow_revision(
        session.id,
        WorkflowRevision(
            expected_base_digest=session.workflow_digest,
            revised_blueprint=revised,
            reason="research no longer needed",
        ),
    )

    assert updated.nodes["research"].status is NodeStatus.STALE
    assert updated.nodes["research"].latest_attempt().output == {"facts": "old"}
    assert updated.nodes["write"].status is NodeStatus.QUEUED
    assert updated.metadata["workflow_revisions"][-1]["removed_node_keys"] == ["research"]


@pytest.mark.asyncio
async def test_apply_workflow_revision_rejects_active_changed_node(
    service: SessionService,
) -> None:
    current = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(
                key="research",
                role="researcher",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="write",
                role="writer",
                requires=("research",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )
    session = await service.create_session(current, orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "research")

    revised = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(key="research", role="researcher", description="v2"),
            WorkflowNodeSpec(key="write", role="writer", requires=("research",)),
        ),
    )
    with pytest.raises(InvalidTransitionError, match="active node cannot be requeued"):
        await service.apply_workflow_revision(
            session.id,
            WorkflowRevision(
                expected_base_digest=session.workflow_digest,
                revised_blueprint=revised,
                reason="research contract changed",
            ),
        )


@pytest.mark.asyncio
async def test_apply_workflow_revision_rejects_failed_removed_node(
    service: SessionService,
) -> None:
    current = WorkflowBlueprint(
        name="dynamic",
        nodes=(
            WorkflowNodeSpec(
                key="research",
                role="researcher",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(key="write", role="writer", requires=("research",)),
        ),
    )
    session = await service.create_session(current, orchestration=SessionOrchestration.DECLARED)
    await _commit_node(service, session.id, "research", failure="provider failed")

    revised = WorkflowBlueprint(
        name="dynamic",
        nodes=(WorkflowNodeSpec(key="write", role="writer"),),
    )
    with pytest.raises(InvalidTransitionError, match="failed node cannot be removed"):
        await service.apply_workflow_revision(
            session.id,
            WorkflowRevision(
                expected_base_digest=session.workflow_digest,
                revised_blueprint=revised,
                reason="research no longer needed",
            ),
        )
