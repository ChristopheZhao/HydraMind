"""Actual Agent receipts retain results without authorizing delivery or new effects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ControlPlane,
    EffectRequestError,
    EffectRequestScope,
    EffectRequestStatus,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    InMemorySessionStore,
    ProposedStateTransition,
    ProposedTransitionKind,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeResult,
    ModelInvocationEvidence,
    ToolCallEvidence,
)
from hydramind.control.session_execution import ExecutionLeaseError
from hydramind.control.session_service import InvalidTransitionError
from hydramind.control.states import AttemptStatus, NodeStatus, SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    StopReason,
    ToolSpec,
    Usage,
)
from hydramind.mas import AgentSpec


def _payload():
    tool = ToolSpec(name="artifact.write_text", description="write", input_schema={"type": "object"})
    return {
        "agent": AgentSpec(id="writer", role="writer", tools=(tool.name,)).model_dump(mode="json"),
        "messages": [Message(role=MessageRole.USER, content="write", name="writer").model_dump(mode="json")],
        "model_role": "writer", "model_hint": "balanced", "max_tokens": None,
        "tools": [tool.model_dump(mode="json")],
    }


async def _runtime(store=None):
    service = SessionService(store or InMemorySessionStore())
    plane = ControlPlane(service, gate_fn=GateRegistry(
        (), profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
    ).to_gate_fn())
    session = await service.create_session(WorkflowBlueprint(name="receipt", nodes=(
        WorkflowNodeSpec(key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY,
                         config={"execution_mode": "subagent", "tools": ["artifact.write_text"]}),
    )), orchestration=SessionOrchestration.DECLARED)
    attempt = await plane.open_node_execution(
        session.id, "work", harness_id="actual-harness", lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="actual-trace", request_payload=_payload(), lease_owner="worker-a",
    )
    return service, plane, session.id, attempt


class _UncopyableDebug:
    def __deepcopy__(self, memo):
        raise AssertionError("debug payload must never be copied into Control")


def _result(*, tool_evidence=()):
    return ExecutionEpisodeResult(
        invocation=InvocationResult(provider_id="fake", content="实际结果", stop_reason=StopReason.END_TURN,
                                    usage=Usage(input_tokens=11, output_tokens=7),
                                    reasoning_content="reasoning", raw={"debug": _UncopyableDebug()}),
        harness_id="actual-harness",
        model_invocations=(ModelInvocationEvidence(model_id="model-a", round_no=0,
                                                   input_tokens=11, output_tokens=7,
                                                   trace_id="actual-trace"),),
        tool_evidence=tool_evidence,
    )


async def _receipt(plane, session_id, attempt, *, result=None):
    return await plane.record_execution_receipt(
        session_id, attempt.id, request_payload=_payload(),
        trace=AgentExecutionTrace(trace_id="actual-trace", session_id=session_id,
                                  node_key="work", execution_id=attempt.id, assignment_id=attempt.assignment_id),
        result=result or _result(), lease_token=attempt.lease_token,
    )


def _outcome(session_id, attempt):
    receipt = attempt.episode_receipt
    result = receipt.result
    return ExecutionEpisodeOutcome(
        session_id=session_id, node_key="work", execution_id=attempt.id, trace_id="actual-trace",
        harness_id="actual-harness", lease_token=attempt.lease_token,
        source_receipt_digest=attempt.episode_receipt_digest,
        report=AgentReport(node_key="work", agent_id="writer", harness_id="actual-harness",
                           execution_id=attempt.id, trace_id="actual-trace", lease_token=attempt.lease_token,
                           output={"text": "最终报告"}),
        final_result="最终报告", model_invocations=result.model_invocations,
        tool_evidence=result.tool_evidence,
        proposed_transitions=(ProposedStateTransition(node_key="work", kind=ProposedTransitionKind.COMPLETE),),
    )


async def test_sqlite_receipt_reclaims_same_attempt_and_commits_only_final_authority(tmp_path):
    path = tmp_path / "sessions.sqlite"
    service, plane, sid, attempt = await _runtime(SqliteSessionStore(path))
    captured = await _receipt(plane, sid, attempt)
    assert captured.admitted_outcome is None
    assert captured.committed_gate_result is None
    assert captured.episode_receipt.result.invocation.raw == {}
    assert captured.episode_receipt.result.invocation.reasoning_content == "reasoning"
    before = await service.get_session(sid)
    assert before.nodes["work"].status is NodeStatus.RUNNING
    assert not before.durable_interactions
    await plane.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="verifier crash")
    rebuilt_service = SessionService(SqliteSessionStore(path))
    rebuilt = ControlPlane(rebuilt_service, gate_fn=plane._gate_fn)
    recoverable = await rebuilt.list_recoverable_node_executions(sid)
    assert [v.id for v in recoverable] == [attempt.id]
    processing = await rebuilt.resume_node_execution(sid, attempt.id, request_payload=_payload(), owner="worker-b")
    assert processing.lease_token != attempt.lease_token
    assert processing.trace_id == attempt.trace_id
    assert processing.episode_receipt.capture_lease_token == attempt.lease_token
    final = _outcome(sid, processing)
    await rebuilt.consume_execution_outcome(sid, final)
    state = await rebuilt_service.get_session(sid)
    assert len(state.nodes["work"].attempts) == 1
    assert state.nodes["work"].latest_attempt().status is AttemptStatus.SUCCEEDED
    assert (await rebuilt.get_node_execution_result(sid, attempt.id)).final_result == "最终报告"
    version = state.version
    await rebuilt.consume_execution_outcome(sid, final)
    assert (await rebuilt_service.get_session(sid)).version == version
    assert await rebuilt.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="late crash") is None
    assert (await rebuilt_service.get_session(sid)).version == version


@pytest.mark.parametrize("field", ["content", "usage", "reasoning", "snapshot", "expected", "all_receipt_fields"])
async def test_corrupt_receipt_or_original_snapshot_refuses_resume_without_write(field):
    service, plane, sid, attempt = await _runtime()
    await _receipt(plane, sid, attempt)
    await plane.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="crash")
    stored = await service.get_session(sid)
    target = stored.nodes["work"].latest_attempt()
    if field == "snapshot":
        target.node_spec_snapshot = None
    elif field == "expected":
        target.episode_receipt_digest = None
    elif field == "all_receipt_fields":
        target.node_spec_snapshot = None
        target.request_digest = None
        target.episode_receipt = None
        target.episode_receipt_digest = None
    else:
        invocation = target.episode_receipt.result.invocation
        update = {"content": "替换结果"} if field == "content" else (
            {"usage": Usage(input_tokens=999)} if field == "usage" else {"reasoning_content": "替换"}
        )
        changed = target.episode_receipt.result.model_copy(update={"invocation": invocation.model_copy(update=update)})
        target.episode_receipt = target.episode_receipt.model_copy(update={"result": changed})
    await service._sessions.put(stored)
    version = stored.version
    with pytest.raises(ExecutionLeaseError):
        await plane.resume_node_execution(sid, attempt.id, request_payload=_payload(), owner="new-owner")
    assert (await service.get_session(sid)).version == version


async def test_processing_claim_and_stale_capture_claim_cannot_prepare_new_effect():
    service, plane, sid, attempt = await _runtime()
    await _receipt(plane, sid, attempt)
    await plane.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="crash")
    processing = await plane.resume_node_execution(sid, attempt.id, request_payload=_payload(), owner="next")
    before = await service.get_session(sid)
    scope = EffectRequestScope(risk_class="write", side_effect_class="artifact", idempotency_scope="task")
    for token in (attempt.lease_token, processing.lease_token):
        with pytest.raises(EffectRequestError):
            await plane.prepare_effect_request(sid, attempt.id, tool_call_id="new-call", tool_name="artifact.write_text",
                                              round_no=1, arguments={}, effect_scope=scope, lease_token=token)
    assert (await service.get_session(sid)).version == before.version


async def _dispatched(plane, sid, attempt):
    scope = EffectRequestScope(risk_class="write", side_effect_class="artifact", idempotency_scope="task")
    request = await plane.prepare_effect_request(
        sid, attempt.id, tool_call_id="call", tool_name="artifact.write_text", round_no=0,
        arguments={"text": "result"}, effect_scope=scope, lease_token=attempt.lease_token,
    )
    return await plane.mark_effect_request_dispatched(
        sid, request.request_id, execution_id=attempt.id, tool_call_id="call", intent_digest=request.intent_digest,
        metadata={"intent_digest": request.intent_digest}, lease_token=attempt.lease_token,
    )


async def test_receipt_requires_all_effects_terminal_and_abort_keeps_unknown_not_success():
    service, plane, sid, attempt = await _runtime()
    request = await _dispatched(plane, sid, attempt)
    version = (await service.get_session(sid)).version
    with pytest.raises(RuntimeError, match="exactly cover"):
        await _receipt(plane, sid, attempt)
    assert (await service.get_session(sid)).version == version
    await plane.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="lost model")
    state = await service.get_session(sid)
    assert state.nodes["work"].latest_attempt().status is AttemptStatus.ABORTED
    assert state.nodes["work"].status is NodeStatus.QUEUED
    assert state.effect_requests[request.request_id].status is EffectRequestStatus.UNKNOWN
    with pytest.raises(RuntimeError, match="cannot complete from unknown"):
        await plane.complete_effect_request(sid, request.request_id, execution_id=attempt.id,
                                            tool_call_id="call", intent_digest=request.intent_digest,
                                            is_error=False, result_content="invented success")


async def test_exact_dispatched_late_completion_does_not_require_current_lease():
    service, plane, sid, attempt = await _runtime()
    request = await _dispatched(plane, sid, attempt)
    state = await service.get_session(sid)
    state.nodes["work"].latest_attempt().lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await service._sessions.put(state)
    result = await plane.complete_effect_request(sid, request.request_id, execution_id=attempt.id,
                                                 tool_call_id="call", intent_digest=request.intent_digest,
                                                 is_error=False, result_content="completed before recovery")
    assert result.status is EffectRequestStatus.SUCCEEDED
    with pytest.raises(ExecutionLeaseError, match="expired"):
        await _receipt(plane, sid, attempt, result=_result(tool_evidence=(ToolCallEvidence(
            tool_call_id="call", tool_name="artifact.write_text", effect_request_id=request.request_id,
        ),)))


async def test_raw_single_agent_interaction_and_child_admission_are_closed_without_write():
    service, plane, sid, attempt = await _runtime()
    interaction_id = durable_interaction_id(sid, "work", attempt.assignment_id)
    version = (await service.get_session(sid)).version
    with pytest.raises(InvalidTransitionError, match="declared TEAM"):
        await plane.start_interaction(sid, interaction_id=interaction_id, node_key="work", execution_id=attempt.id,
                                      interaction_kind="subagent", team_id=None, protocol_mode=None, topology=None)
    with pytest.raises(InvalidTransitionError, match="declared TEAM"):
        await plane.admit_child_execution(sid, interaction_id=interaction_id, node_key="work", execution_id=attempt.id,
                                          interaction_kind="subagent", turn_index=0, actor_id="writer",
                                          request_payload={}, harness_id="actual-harness", trace_id="child-trace",
                                          lease_owner="fake-parent")
    assert (await service.get_session(sid)).version == version


@pytest.mark.parametrize("corruption", ["assignment", "gate", "role", "authorization_proposal"])
async def test_final_reader_rejects_single_source_corruption(corruption):
    from hydramind.control.gate_contracts import CheckStatus

    service, plane, sid, attempt = await _runtime()
    captured = await _receipt(plane, sid, attempt)
    await plane.consume_execution_outcome(sid, _outcome(sid, captured))
    state = await service.get_session(sid)
    actual = state.nodes["work"].latest_attempt()
    if corruption == "assignment":
        actual.assignment_id = "forged-old-assignment"
    elif corruption == "gate":
        gate = actual.committed_gate_result
        check = gate.evaluator_results[0].model_copy(update={"status": CheckStatus.FAILED})
        actual.committed_gate_result = gate.model_copy(update={"evaluator_results": (check,)})
    elif corruption == "role":
        actual.admitted_outcome = actual.admitted_outcome.model_copy(update={
            "report": actual.admitted_outcome.report.model_copy(update={"agent_id": "foreign-role"}),
        })
    else:
        actual.transition_authorizations[0] = actual.transition_authorizations[0].model_copy(update={
            "proposal_digest": "sha256:" + "0" * 64,
        })
    await service._sessions.put(state)
    with pytest.raises(ExecutionLeaseError):
        await plane.get_node_execution_result(sid, attempt.id)


@pytest.mark.parametrize("change", ["failure", "proposal", "final_result", "source"])
async def test_receipt_does_not_authorize_forged_final_proposal(change):
    from hydramind.control.episode_contracts import FailureCategory

    service, plane, sid, attempt = await _runtime()
    captured = await _receipt(plane, sid, attempt)
    final = _outcome(sid, captured)
    changes = {
        "failure": {"failure": FailureCategory.MODEL_ERROR},
        "proposal": {"proposed_transitions": (ProposedStateTransition(node_key="work", kind=ProposedTransitionKind.FAIL),)},
        "final_result": {"final_result": "unbound content"},
        "source": {"source_receipt_digest": "sha256:" + "0" * 64},
    }
    version = (await service.get_session(sid)).version
    with pytest.raises(ExecutionLeaseError):
        await plane.consume_execution_outcome(sid, final.model_copy(update=changes[change]))
    assert (await service.get_session(sid)).version == version


async def test_fresh_model_claim_rejects_terminal_session_before_harness():
    from hydramind.control.session_execution import assert_node_agent_execution_claim
    from hydramind.control.states import SessionStatus

    service, _, sid, attempt = await _runtime()
    state = await service.get_session(sid)
    actual = state.nodes["work"].latest_attempt()
    assert_node_agent_execution_claim(state, actual, lease_token=attempt.lease_token)
    for status in (SessionStatus.CANCELLED, SessionStatus.FAILED, SessionStatus.WAITING_GATE):
        state.status = status
        with pytest.raises(ExecutionLeaseError, match="current running SUBAGENT"):
            assert_node_agent_execution_claim(state, actual, lease_token=attempt.lease_token)


async def test_final_gate_rebases_only_the_same_claim_heartbeat_snapshot():
    service, plane, sid, attempt = await _runtime()
    captured = await _receipt(plane, sid, attempt)
    original_gate = plane._gate_fn
    evaluated = 0

    async def heartbeat_during_gate(session, node, outcome):
        nonlocal evaluated
        evaluated += 1
        await plane.heartbeat_node_execution_lease(sid, attempt.id, lease_token=attempt.lease_token)
        return await original_gate(session, node, outcome)

    plane._gate_fn = heartbeat_during_gate
    await plane.consume_execution_outcome(sid, _outcome(sid, captured))
    assert evaluated == 1
    actual = (await service.get_session(sid)).nodes["work"].latest_attempt()
    assert actual.status is AttemptStatus.SUCCEEDED
    assert actual.id == attempt.id


@pytest.mark.parametrize("change", ["metadata", "different_claim", "lease_release"])
async def test_final_gate_does_not_rebase_semantic_or_claim_changes(change):
    from hydramind.control.store import SessionStoreConflictError

    service, plane, sid, attempt = await _runtime()
    captured = await _receipt(plane, sid, attempt)
    original_gate = plane._gate_fn
    after_other_write = None

    async def change_during_gate(session, node, outcome):
        nonlocal after_other_write
        await plane.heartbeat_node_execution_lease(sid, attempt.id, lease_token=attempt.lease_token)
        if change == "metadata":
            await service.update_session_metadata(sid, {"new-semantic-input": "changed"})
        else:
            await plane.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="claim released")
            if change == "different_claim":
                await plane.resume_node_execution(sid, attempt.id, request_payload=_payload(), owner="other-worker")
        after_other_write = (await service.get_session(sid)).version
        return await original_gate(session, node, outcome)

    plane._gate_fn = change_during_gate
    with pytest.raises(SessionStoreConflictError):
        await plane.consume_execution_outcome(sid, _outcome(sid, captured))
    state = await service.get_session(sid)
    assert state.version == after_other_write
    actual = state.nodes["work"].latest_attempt()
    assert actual.admitted_outcome is None
    assert actual.committed_gate_result is None


async def test_actor_tool_subset_fences_raw_admission_and_new_effects():
    service = SessionService(InMemorySessionStore())
    plane = ControlPlane(service)
    actor = AgentSpec(id="writer-a", role="writer", tools=("artifact.write_text",))
    session = await service.create_session(WorkflowBlueprint(name="actor-subset", nodes=(
        WorkflowNodeSpec(key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY,
                         config={"execution_mode": "subagent", "tools": ["artifact.write_text", "artifact.delete"],
                                 "mas_agent": actor.model_dump(mode="json")}),
    )), orchestration=SessionOrchestration.DECLARED)
    payload = _payload()
    payload["agent"] = actor.model_dump(mode="json")
    broader = {**payload, "agent": actor.model_copy(update={"tools": ("artifact.write_text", "artifact.delete")}).model_dump(mode="json"),
               "tools": [*payload["tools"], ToolSpec(name="artifact.delete", description="delete").model_dump(mode="json")]}
    with pytest.raises(ExecutionLeaseError, match="permissions"):
        await plane.open_node_execution(session.id, "work", harness_id="actual-harness", lease_mode=ExecutionLeaseMode.LEASED,
                                        trace_id="actual-trace", request_payload=broader, lease_owner="worker")
    assert (await service.get_session(session.id)).version == session.version
    attempt = await plane.open_node_execution(session.id, "work", harness_id="actual-harness", lease_mode=ExecutionLeaseMode.LEASED,
                                              trace_id="actual-trace", request_payload=payload, lease_owner="worker")
    version = (await service.get_session(session.id)).version
    scope = EffectRequestScope(risk_class="write", side_effect_class="artifact", idempotency_scope="task")
    with pytest.raises(EffectRequestError, match="not admitted"):
        await plane.prepare_effect_request(session.id, attempt.id, tool_call_id="delete", tool_name="artifact.delete",
                                           round_no=0, arguments={}, effect_scope=scope, lease_token=attempt.lease_token)
    assert (await service.get_session(session.id)).version == version


async def test_original_r2_wrong_profile_is_readable_diagnostic_without_delivery_or_main_disposition():
    from hydramind.control import (
        DecisionRefusedError,
        GateRoute,
        GoalWorkflowProposal,
        NodeResolution,
        OrchestratorDecision,
        OrchestratorDecisionTrigger,
        TaskContract,
        VerifierProofStatus,
        VerifierResult,
    )
    from hydramind.control.episode_contracts import ArtifactVerificationEvidence
    from hydramind.control.gate_contracts import canonical_contract_digest
    from hydramind.control.verifier_contracts import (
        ARTIFACT_PROFILE_REF,
        persisted_contract_provenance,
    )
    from hydramind.gating import VerifierFeedbackEvaluator
    from tests.goal_control import goal_execution_profile

    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _proposal: None)
    plane = ControlPlane(service, gate_fn=GateRegistry(
        [VerifierFeedbackEvaluator()], profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
    ).to_gate_fn())
    contract = TaskContract(expected_artifacts=("brief.md",))
    session = await service.create_goal_session(GoalWorkflowProposal(
        goal={"objective": "write brief"}, blueprint=WorkflowBlueprint(name="r2-source", nodes=(
            WorkflowNodeSpec(key="work", role="writer", gate_policy=BUILTIN_REQUIRED_GATE_POLICY,
                             config={"task_contract": contract.model_dump(mode="json")}),
        )),
    ), orchestration=SessionOrchestration.AUTONOMOUS, effective_execution_profile=goal_execution_profile())
    attempt = await plane.open_node_execution(session.id, "work", harness_id="source-harness",
                                              lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="source-trace")
    state = await service.get_session(session.id)
    provenance = persisted_contract_provenance(session=state, node_key="work")
    proof = VerifierResult(
        session_id=session.id, node_key="work", execution_id=attempt.id, trace_id="source-trace",
        evaluator_ref="artifact.exists", evaluator_profile_ref=ARTIFACT_PROFILE_REF, evaluator_profile_version="1",
        evaluator_profile_digest="sha256:" + "0" * 64,
        task_contract_ref=provenance.task_contract_ref, task_contract_digest=provenance.task_contract_digest,
        proof_status=VerifierProofStatus.FAILED, artifact_refs=("brief.md",),
        artifact_evidence=ArtifactVerificationEvidence(missing_refs=("brief.md",)),
    )
    report = AgentReport(node_key="work", agent_id="writer", harness_id="source-harness", execution_id=attempt.id,
                         trace_id="source-trace", output={"text": "diagnostic"}, verifier_results=(proof,))
    outcome = ExecutionEpisodeOutcome(
        session_id=session.id, node_key="work", execution_id=attempt.id, trace_id="source-trace",
        harness_id="source-harness", report=report, final_result="diagnostic", verifier_evidence=(proof,),
        proposed_transitions=(ProposedStateTransition(node_key="work", kind=ProposedTransitionKind.COMPLETE),),
    )
    decision = await plane.consume_execution_outcome(session.id, outcome)
    assert decision.gate_route is GateRoute.UNVERIFIABLE
    assert decision.gate.halting_fact.reason_code == "verifier_profile_mismatch"
    assert (await plane.get_node_execution_result(session.id, attempt.id, require_authorized=False)) == outcome
    with pytest.raises(ExecutionLeaseError, match="profile"):
        await plane.get_node_execution_result(session.id, attempt.id, require_authorized=True)
    reserved = await plane.reserve_decision_round(session.id)
    version = reserved.version
    with pytest.raises(DecisionRefusedError, match="unverifiable allows orchestrator no decision"):
        await plane.consume_orchestrator_decision(session.id, OrchestratorDecision(
            round=reserved.decision_rounds_used, trigger=OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
            expected_base_digest=reserved.workflow_digest, delta_digest=canonical_contract_digest({}),
            gate_id=decision.gate.id, resolution=NodeResolution.ACCEPT,
        ))
    assert (await service.get_session(session.id)).version == version
    corrupt = await service.get_session(session.id)
    actual = corrupt.nodes["work"].latest_attempt()
    changed = proof.model_copy(update={"evaluator_profile_digest": "sha256:" + "1" * 64})
    actual.admitted_outcome = outcome.model_copy(update={
        "verifier_evidence": (changed,), "report": report.model_copy(update={"verifier_results": (changed,)}),
    })
    await service._sessions.put(corrupt)
    with pytest.raises(ExecutionLeaseError, match="final facts"):
        await plane.get_node_execution_result(session.id, attempt.id, require_authorized=False)


async def test_closed_explicit_unknown_read_keeps_source_while_new_and_prepared_require_claim():
    service, plane, sid, attempt = await _runtime()
    closed = await _dispatched(plane, sid, attempt)
    scope = EffectRequestScope(risk_class="write", side_effect_class="artifact", idempotency_scope="task")
    prepared = await plane.prepare_effect_request(
        sid, attempt.id, tool_call_id="prepared", tool_name="artifact.write_text", round_no=1,
        arguments={"text": "prepared"}, effect_scope=scope, lease_token=attempt.lease_token,
    )
    await plane.abort_node_execution(sid, attempt.id, lease_token=attempt.lease_token, reason="lost worker")
    version = (await service.get_session(sid)).version
    read = await plane.prepare_effect_request(
        sid, attempt.id, request_id=closed.request_id, tool_call_id="redelivery", tool_name="artifact.write_text",
        round_no=2, arguments={"text": "result"}, effect_scope=scope,
    )
    assert read.status is EffectRequestStatus.UNKNOWN
    assert read.execution_id == attempt.id
    for request_id, arguments in ((None, {}), (prepared.request_id, {"text": "prepared"})):
        with pytest.raises(EffectRequestError):
            await plane.prepare_effect_request(
                sid, attempt.id, request_id=request_id, tool_call_id="new", tool_name="artifact.write_text",
                round_no=2, arguments=arguments, effect_scope=scope, lease_token=attempt.lease_token,
            )
    assert (await service.get_session(sid)).version == version


@pytest.mark.parametrize("entry", ["declared_create", "goal_create", "revision"])
async def test_mismatched_agent_role_is_refused_by_common_admission_without_write(entry):
    from hydramind.control import GoalWorkflowProposal, WorkflowRevision
    from hydramind.control.workflow_contract import WorkflowAdmissionError
    from tests.goal_control import goal_execution_profile

    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _proposal: None)
    bad = WorkflowBlueprint(name="bad-role", nodes=(WorkflowNodeSpec(key="work", role="writer", config={
        "mas_agent": AgentSpec(id="distinct-actor", role="reviewer").model_dump(mode="json"),
    }),))
    if entry == "revision":
        good = WorkflowBlueprint(name="good-role", nodes=(WorkflowNodeSpec(key="work", role="writer", config={
            "mas_agent": AgentSpec(id="distinct-actor", role="writer").model_dump(mode="json"),
        }),))
        original = await service.create_session(good, orchestration=SessionOrchestration.DECLARED)
        before = (await service.get_session(original.id)).model_dump(mode="json")
        with pytest.raises(WorkflowAdmissionError, match="role must match"):
            await service.apply_workflow_revision(original.id, WorkflowRevision(
                expected_base_digest=original.workflow_digest, revised_blueprint=bad, reason="change actor role",
            ))
        assert (await service.get_session(original.id)).model_dump(mode="json") == before
    else:
        with pytest.raises(WorkflowAdmissionError, match="role must match"):
            if entry == "declared_create":
                await service.create_session(bad, orchestration=SessionOrchestration.DECLARED)
            else:
                await service.create_goal_session(GoalWorkflowProposal(goal={"objective": "write"}, blueprint=bad),
                                                   orchestration=SessionOrchestration.AUTONOMOUS,
                                                   effective_execution_profile=goal_execution_profile())
        assert await store.all_ids() == []


async def test_receipt_cas_retries_same_result_after_same_claim_heartbeat():
    from hydramind.control.store import SessionStoreConflictError

    class HeartbeatDuringReceiptStore(InMemorySessionStore):
        service = None
        injected = False
        captures = 0

        async def put(self, session):
            actual = session.nodes["work"].latest_attempt()
            if actual is not None and actual.episode_receipt is not None and not self.injected:
                self.injected = True
                await self.service.heartbeat_execution_lease(session.id, actual.id, lease_token=actual.lease_token)
                raise SessionStoreConflictError("same claim heartbeat won receipt CAS")
            if actual is not None and actual.episode_receipt is not None:
                self.captures += 1
            await super().put(session)

    store = HeartbeatDuringReceiptStore()
    service, plane, sid, attempt = await _runtime(store)
    store.service = service
    captured = await _receipt(plane, sid, attempt)
    state = await service.get_session(sid)
    assert store.injected and store.captures == 1
    assert len(state.nodes["work"].attempts) == 1
    assert captured.id == attempt.id
    assert captured.episode_receipt.result.invocation.content == "实际结果"
    assert captured.admitted_outcome is None


@pytest.mark.parametrize("corruption", ["assignment", "spec"])
@pytest.mark.parametrize("entry", ["facade", "service"])
async def test_current_session_completion_rejects_historical_execution_scope(corruption, entry):
    from hydramind.control.control_reports import evaluate_session_transition_gate
    from hydramind.orchestration.agent import OrchestratorAgent

    store = InMemorySessionStore()
    service, plane, sid, attempt = await _runtime(store)
    captured = await _receipt(plane, sid, attempt)
    await plane.consume_execution_outcome(sid, _outcome(sid, captured))
    completed_node = await service.get_session(sid)
    proposal = OrchestratorAgent.session_completion_proposal(completed_node, ("work",))
    original_gate = evaluate_session_transition_gate(proposal)
    if corruption == "assignment":
        completed_node.nodes["work"].assignment_id = "foreign-current-assignment"
    else:
        completed_node.workflow_blueprint = completed_node.workflow_blueprint.model_copy(update={
            "nodes": (completed_node.workflow_blueprint.nodes[0].model_copy(update={
                "description": "a different current task specification",
            }),),
        })
    await store.put(completed_node)
    before = await service.get_session(sid)
    # Explicit historical delivery remains readable; it cannot complete the
    # current task or project its old report into the current session summary.
    historical = await plane.get_node_execution_result(sid, attempt.id)
    assert historical.report.output == {"text": "最终报告"}
    with pytest.raises(ExecutionLeaseError, match="stale"):
        if entry == "facade":
            await plane.consume_session_transition_proposal(sid, proposal)
        else:
            await service.commit_session_transition(sid, proposal, original_gate,
                                                    expected_session_version=before.version)
    after = await service.get_session(sid)
    assert after.model_dump_json() == before.model_dump_json()
    assert after.committed_session_transition is None and after.summary_output == {}


@pytest.mark.parametrize("field,value", [
    ("status", "unknown"), ("execution_id", "foreign-execution"),
    ("node_key", "foreign-node"), ("tool_call_id", "foreign-call"),
    ("tool_name", "artifact.delete"), ("round_no", 99),
    ("trace_id", "foreign-trace"), ("intent_digest", "sha256:" + "0" * 64),
    ("is_error", True),
])
async def test_late_effect_completion_refuses_inconsistent_original_ledger(field, value):
    from hydramind.control.states import ToolExecutionStatus

    store = InMemorySessionStore()
    service, plane, sid, attempt = await _runtime(store)
    request = await _dispatched(plane, sid, attempt)
    state = await service.get_session(sid)
    tool = state.nodes["work"].latest_attempt().tool_executions[0]
    if field == "intent_digest":
        tool.metadata["intent_digest"] = value
    else:
        setattr(tool, field, ToolExecutionStatus(value) if field == "status" else value)
    await store.put(state)
    before = await service.get_session(sid)
    with pytest.raises(EffectRequestError, match="source conflicts"):
        await plane.complete_effect_request(sid, request.request_id, execution_id=attempt.id,
            tool_call_id="call", intent_digest=request.intent_digest, is_error=False,
            result_content="a late callback cannot repair conflicting ledger facts")
    after = await service.get_session(sid)
    assert after.model_dump_json() == before.model_dump_json()
    assert after.effect_requests[request.request_id].status is EffectRequestStatus.DISPATCHED
