"""S3 WP1 contract tests for typed execution-outcome admission."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ControlPlane,
    EffectRequestScope,
    EffectRequestStatus,
    EpisodeAdmissionConflictError,
    EpisodeAdmissionError,
    EpisodeAdmissionStatus,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    InMemorySessionStore,
    ModelInvocationEvidence,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    SqliteSessionStore,
    ToolCallEvidence,
    ToolExecutionStatus,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.episode_admission import validate_episode_outcome
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry


async def _runtime(
    *,
    lease_mode: ExecutionLeaseMode = ExecutionLeaseMode.NO_LEASE,
    store=None,
    explicit_no_gate: bool = False,
):
    service = SessionService(store or InMemorySessionStore())
    plane = ControlPlane(
        service,
        gate_fn=(
            GateRegistry(
                (),
                profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
                profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
            ).to_gate_fn()
            if explicit_no_gate
            else None
        ),
    )
    session = await service.create_session(
        WorkflowBlueprint(
            name="episode-admission",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="worker",
                    gate_policy=(BUILTIN_NO_GATE_POLICY if explicit_no_gate else None),
                ),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    execution = await plane.open_node_execution(
        session.id,
        "work",
        harness_id="test-harness",
        lease_mode=lease_mode,
        trace_id="trace-1",
    )
    return service, plane, session, execution


def _outcome(
    session_id: str,
    execution_id: str,
    *,
    lease_token: str | None = None,
    output: dict | None = None,
    tool_evidence: tuple[ToolCallEvidence, ...] = (),
) -> ExecutionEpisodeOutcome:
    report = AgentReport(
        node_key="work",
        agent_id="worker",
        harness_id="test-harness",
        execution_id=execution_id,
        trace_id="trace-1",
        lease_token=lease_token,
        output=output or {"result": "ok"},
    )
    return ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key="work",
        execution_id=execution_id,
        trace_id="trace-1",
        harness_id="test-harness",
        lease_token=lease_token,
        report=report,
        tool_evidence=tool_evidence,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="work",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )


def test_episode_contract_forbids_unknown_fields_and_digest_is_canonical() -> None:
    first = _outcome("session-1", "execution-1", output={"a": 1, "b": 2})
    reordered = _outcome("session-1", "execution-1", output={"b": 2, "a": 1})
    assert first.canonical_digest() == reordered.canonical_digest()
    with pytest.raises(ValidationError, match="extra_forbidden"):
        ExecutionEpisodeOutcome.model_validate(
            {**first.model_dump(mode="json"), "ignored_identity": "bad"}
        )


@pytest.mark.asyncio
async def test_admission_deep_snapshot_duplicate_and_conflict_are_zero_pollution() -> None:
    service, plane, session, execution = await _runtime()
    outcome = _outcome(
        session.id,
        execution.id,
        output={"nested": {"value": 1}},
    )
    original = ExecutionEpisodeOutcome.model_validate_json(outcome.canonical_json())
    await plane.consume_execution_outcome(session.id, outcome)

    outcome.report.output["nested"]["value"] = 2
    stored = await service.get_session(session.id)
    attempt = stored.nodes["work"].latest_attempt()
    assert attempt is not None
    assert attempt.admitted_outcome is not None
    assert attempt.admitted_outcome.report.output["nested"]["value"] == 1
    assert attempt.admitted_outcome_digest == original.canonical_digest()

    before_duplicate = stored.model_dump(mode="json")
    await plane.consume_execution_outcome(session.id, original)
    assert (await service.get_session(session.id)).model_dump(mode="json") == before_duplicate

    before_conflict = (await service.get_session(session.id)).model_dump(mode="json")
    with pytest.raises(EpisodeAdmissionConflictError, match="different outcome"):
        await plane.consume_execution_outcome(session.id, outcome)
    assert (await service.get_session(session.id)).model_dump(mode="json") == before_conflict


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["empty", "multiple", "wrong-node", "failed-complete"])
async def test_proposal_shape_rejects_before_mutation(case: str) -> None:
    service, _plane, session, execution = await _runtime()
    outcome = _outcome(session.id, execution.id)
    if case == "empty":
        candidate = outcome.model_copy(update={"proposed_transitions": ()})
    elif case == "multiple":
        candidate = outcome.model_copy(
            update={"proposed_transitions": outcome.proposed_transitions * 2}
        )
    elif case == "wrong-node":
        candidate = outcome.model_copy(
            update={
                "proposed_transitions": (
                    ProposedStateTransition(
                        node_key="other",
                        kind=ProposedTransitionKind.COMPLETE,
                    ),
                )
            }
        )
    else:
        candidate = outcome.model_copy(update={"failure": FailureCategory.UNKNOWN})
    before = (await service.get_session(session.id)).model_dump(mode="json")
    with pytest.raises(EpisodeAdmissionError):
        await service.validate_execution_outcome(session.id, candidate)
    assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_authoritative_harness_and_lease_modes_fail_closed() -> None:
    service, _plane, session, execution = await _runtime()
    mismatch = _outcome(session.id, execution.id).model_copy(
        update={"harness_id": "self-reported-other"}
    )
    before = (await service.get_session(session.id)).model_dump(mode="json")
    with pytest.raises(EpisodeAdmissionError, match="harness_id"):
        await service.validate_execution_outcome(session.id, mismatch)
    with pytest.raises(EpisodeAdmissionError, match="NO_LEASE"):
        await service.validate_execution_outcome(
            session.id,
            _outcome(session.id, execution.id, lease_token="forged"),
        )
    assert (await service.get_session(session.id)).model_dump(mode="json") == before

    leased_service, leased_plane, leased_session, leased_execution = await _runtime(
        lease_mode=ExecutionLeaseMode.LEASED
    )
    leased = await leased_plane.grant_node_execution_lease(
        leased_session.id,
        "work",
        leased_execution.id,
        owner="worker-1",
        ttl_seconds=60,
    )
    with pytest.raises(EpisodeAdmissionError, match="requires a lease token"):
        await leased_service.validate_execution_outcome(
            leased_session.id,
            _outcome(leased_session.id, leased_execution.id),
        )
    valid = _outcome(
        leased_session.id,
        leased_execution.id,
        lease_token=leased.lease_token,
    )
    snapshot = await leased_service.get_session(leased_session.id)
    with pytest.raises(EpisodeAdmissionError, match="expired"):
        validate_episode_outcome(
            snapshot,
            valid,
            as_of=datetime.now(UTC) + timedelta(minutes=2),
        )
    admitted = await leased_service.validate_execution_outcome(
        leased_session.id,
        valid,
    )
    assert admitted.admission.status is EpisodeAdmissionStatus.ADMITTED


@pytest.mark.asyncio
async def test_verification_failure_uses_verifier_evidence_not_report_error() -> None:
    service, _plane, session, execution = await _runtime()
    failed = VerifierResult(
        session_id=session.id,
        node_key="work",
        execution_id=execution.id,
        trace_id="trace-1",
        evaluator_ref="quality",
        evaluator_profile_ref="test.quality",
        evaluator_profile_version="1",
        evaluator_profile_digest="sha256:" + "1" * 64,
        task_contract_ref="workflow://test/task-contract",
        task_contract_digest="sha256:" + "2" * 64,
        proof_status=VerifierProofStatus.FAILED,
    )
    base = _outcome(session.id, execution.id)
    report = base.report.model_copy(update={"verifier_results": (failed,)})
    outcome = base.model_copy(
        update={
            "report": report,
            "failure": FailureCategory.VERIFICATION_FAILED,
            "verifier_evidence": (failed,),
            "proposed_transitions": (
                ProposedStateTransition(
                    node_key="work",
                    kind=ProposedTransitionKind.FAIL,
                ),
            ),
        }
    )
    admitted = await service.validate_execution_outcome(session.id, outcome)
    assert admitted.admission.status is EpisodeAdmissionStatus.ADMITTED
    assert admitted.admission.snapshot.report.error is None


@pytest.mark.asyncio
async def test_effect_evidence_joins_authoritative_request_and_tool_history() -> None:
    service, _plane, session, execution = await _runtime()
    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="external.send",
        round_no=1,
        arguments={"url": "https://example.test"},
        effect_scope=EffectRequestScope(
            risk_class="network",
            side_effect_class="external_write",
            idempotency_scope="request",
        ),
        trace_id="trace-1",
    )
    await service.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        metadata={"intent_digest": request.intent_digest},
    )
    await service.complete_effect_request(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        is_error=False,
        result_content="ok",
    )
    evidence = ToolCallEvidence(
        tool_call_id="call-1",
        tool_name="external.send",
        round_no=1,
        effect_request_id=request.request_id,
    )
    corrupt_history = await service.get_session(session.id)
    linked = corrupt_history.nodes["work"].latest_attempt()
    assert linked is not None
    linked.tool_executions[0].metadata["intent_digest"] = "sha256:wrong"
    with pytest.raises(EpisodeAdmissionError, match="does not match Control history"):
        validate_episode_outcome(
            corrupt_history,
            _outcome(session.id, execution.id, tool_evidence=(evidence,)),
            as_of=datetime.now(UTC),
        )
    admitted = await service.validate_execution_outcome(
        session.id,
        _outcome(session.id, execution.id, tool_evidence=(evidence,)),
    )
    assert admitted.admission.status is EpisodeAdmissionStatus.ADMITTED

    pure_service, _plane, pure_session, pure_execution = await _runtime()
    pure = await pure_service.validate_execution_outcome(
        pure_session.id,
        _outcome(pure_session.id, pure_execution.id),
    )
    assert pure.admission.status is EpisodeAdmissionStatus.ADMITTED

    missing_service, _plane, missing_session, missing_execution = await _runtime()
    missing = ToolCallEvidence(tool_call_id="call-x", tool_name="external.send")
    with pytest.raises(EpisodeAdmissionError, match="no effect_request_id"):
        await missing_service.validate_execution_outcome(
            missing_session.id,
            _outcome(
                missing_session.id,
                missing_execution.id,
                tool_evidence=(missing,),
            ),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        EffectRequestStatus.PREPARED,
        EffectRequestStatus.DISPATCHED,
        EffectRequestStatus.FAILED,
        EffectRequestStatus.UNKNOWN,
    ],
)
async def test_non_success_effect_state_cannot_masquerade_as_success(
    status: EffectRequestStatus,
) -> None:
    service, _plane, session, execution = await _runtime()
    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-state",
        tool_name="external.send",
        round_no=1,
        arguments={"value": 1},
        effect_scope=EffectRequestScope(
            risk_class="network",
            side_effect_class="external_write",
            idempotency_scope="request",
        ),
        trace_id="trace-1",
    )
    snapshot = await service.get_session(session.id)
    snapshot.effect_requests[request.request_id].status = status
    evidence = ToolCallEvidence(
        tool_call_id="call-state",
        tool_name="external.send",
        round_no=1,
        effect_request_id=request.request_id,
    )
    outcome = _outcome(session.id, execution.id, tool_evidence=(evidence,))
    before = (await service.get_session(session.id)).model_dump(mode="json")
    with pytest.raises(EpisodeAdmissionError, match="not succeeded"):
        validate_episode_outcome(snapshot, outcome, as_of=datetime.now(UTC))
    assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_control_has_one_outcome_api_and_sqlite_replays_identity(tmp_path) -> None:
    path = tmp_path / "episode.db"
    _service, plane, session, execution = await _runtime(
        store=SqliteSessionStore(path)
    )
    assert not hasattr(ControlPlane, "open_runtime_decision")
    outcome = _outcome(session.id, execution.id)
    decision = await plane.consume_execution_outcome(session.id, outcome)
    assert decision.execution_id == execution.id

    restarted = SessionService(SqliteSessionStore(path))
    stored = await restarted.get_session(session.id)
    attempt = stored.nodes["work"].latest_attempt()
    assert attempt is not None
    assert attempt.harness_id == "test-harness"
    assert attempt.lease_mode is ExecutionLeaseMode.NO_LEASE
    assert attempt.trace_id == "trace-1"
    assert attempt.admitted_outcome_digest == outcome.canonical_digest()
    assert attempt.admitted_outcome == outcome


@pytest.mark.asyncio
async def test_duplicate_atomic_commit_is_idempotent() -> None:
    service, plane, session, execution = await _runtime(explicit_no_gate=True)
    outcome = _outcome(session.id, execution.id)
    first = await plane.consume_execution_outcome(session.id, outcome)
    before = await service.get_session(session.id)
    decision = await plane.consume_execution_outcome(session.id, outcome)
    after = await service.get_session(session.id)
    assert first.node_status is NodeStatus.COMPLETED
    assert decision.execution_id == execution.id
    assert after.nodes["work"].status.value == "completed"
    assert after.version == before.version


@pytest.mark.asyncio
async def test_pause_commit_failure_is_zero_pollution_and_retry_is_single_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed store put leaves no prefix; retry writes one complete pause."""

    service, plane, session, execution = await _runtime()
    original = service._sessions.put
    put_calls = 0

    async def fail_once(*args, **kwargs):
        nonlocal put_calls
        put_calls += 1
        if put_calls == 1:
            raise RuntimeError("injected post-gate apply failure")
        return await original(*args, **kwargs)

    monkeypatch.setattr(service._sessions, "put", fail_once)
    outcome = _outcome(session.id, execution.id)

    with pytest.raises(RuntimeError, match="injected"):
        await plane.consume_execution_outcome(session.id, outcome)

    interrupted = await service.get_session(session.id)
    assert len(interrupted.nodes["work"].gates) == 0
    assert interrupted.status is SessionStatus.RUNNING
    assert interrupted.nodes["work"].status is NodeStatus.RUNNING
    attempt = interrupted.nodes["work"].latest_attempt()
    assert attempt is not None
    assert attempt.admitted_outcome is None
    assert attempt.committed_gate_result is None
    assert attempt.transition_authorizations == []

    recovered = await plane.consume_execution_outcome(session.id, outcome)
    assert recovered.kind is RuntimeDecisionKind.AWAIT_GATE

    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.WAITING_GATE
    assert stored.nodes["work"].status is NodeStatus.PENDING_GATE
    assert len(stored.nodes["work"].gates) == 1
    assert put_calls == 2


@pytest.mark.asyncio
async def test_model_evidence_requires_the_authoritative_trace() -> None:
    service, _plane, session, execution = await _runtime()
    outcome = _outcome(session.id, execution.id).model_copy(
        update={
            "model_invocations": (
                ModelInvocationEvidence(model_id="model-without-trace"),
            )
        }
    )
    with pytest.raises(EpisodeAdmissionError, match="trace_id None"):
        await service.validate_execution_outcome(session.id, outcome)

    valid = outcome.model_copy(
        update={
            "model_invocations": (
                ModelInvocationEvidence(
                    model_id="model-with-trace",
                    trace_id="trace-1",
                ),
            )
        }
    )
    admitted = await service.validate_execution_outcome(session.id, valid)
    assert admitted.admission.status is EpisodeAdmissionStatus.ADMITTED


@pytest.mark.asyncio
async def test_failed_then_succeeded_effect_history_admits_and_replays_sqlite(
    tmp_path,
) -> None:
    path = tmp_path / "effect-history.db"
    service, plane, session, execution = await _runtime(
        store=SqliteSessionStore(path),
        explicit_no_gate=True,
    )
    scope = EffectRequestScope(
        risk_class="network",
        side_effect_class="external_write",
        idempotency_scope="request",
    )
    evidence: list[ToolCallEvidence] = []
    for round_no, is_error in ((1, True), (2, False)):
        request = await service.prepare_effect_request(
            session.id,
            execution.id,
            tool_call_id="provider-retry-id",
            tool_name="external.send",
            round_no=round_no,
            arguments={"attempt": round_no},
            effect_scope=scope,
            trace_id="trace-1",
        )
        await service.mark_effect_request_dispatched(
            session.id,
            request.request_id,
            execution_id=execution.id,
            tool_call_id="provider-retry-id",
            intent_digest=request.intent_digest,
            metadata={"intent_digest": request.intent_digest},
        )
        await service.complete_effect_request(
            session.id,
            request.request_id,
            execution_id=execution.id,
            tool_call_id="provider-retry-id",
            intent_digest=request.intent_digest,
            is_error=is_error,
            result_content="failed" if is_error else "recovered",
        )
        evidence.append(
            ToolCallEvidence(
                tool_call_id="provider-retry-id",
                tool_name="external.send",
                round_no=round_no,
                is_error=is_error,
                effect_request_id=request.request_id,
            )
        )

    outcome = _outcome(
        session.id,
        execution.id,
        tool_evidence=tuple(evidence),
    )
    await plane.consume_execution_outcome(session.id, outcome)

    restarted = SessionService(SqliteSessionStore(path))
    replayed = await restarted.get_session(session.id)
    attempt = replayed.nodes["work"].latest_attempt()
    assert attempt is not None
    assert [item.status for item in attempt.tool_executions] == [
        ToolExecutionStatus.FAILED,
        ToolExecutionStatus.SUCCEEDED,
    ]
    assert [item.status for item in replayed.effect_requests.values()] == [
        EffectRequestStatus.FAILED,
        EffectRequestStatus.SUCCEEDED,
    ]
    assert attempt.admitted_outcome == outcome
    assert attempt.admitted_outcome_digest == outcome.canonical_digest()
