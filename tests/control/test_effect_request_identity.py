"""S2B WP1/WP2 tests for Control-owned durable effect requests."""

from __future__ import annotations

from datetime import timedelta
from typing import cast

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    EffectRequestError,
    EffectRequestScope,
    EffectRequestStatus,
    ExecutionLeaseMode,
    InMemorySessionStore,
    SessionService,
    SessionStore,
    SqliteSessionStore,
    ToolExecutionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration


def _blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="effect-request-test",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _two_node_blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="effect-request-lineage-test",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="other",
                role="reviewer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _scope() -> EffectRequestScope:
    return EffectRequestScope(
        risk_class="external_call",
        side_effect_class="external_request",
        idempotency_scope="external_provider",
    )


async def _running_execution(
    service: SessionService,
    *,
    lease_mode: ExecutionLeaseMode = ExecutionLeaseMode.NO_LEASE,
):
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "work")
    execution = await service.start_node_execution(
        session.id,
        "work",
        harness_id="effect-request-test-harness",
        lease_mode=lease_mode,
        trace_id="trace-1",
    )
    return session, execution


async def test_identical_new_calls_get_distinct_control_ids_and_secret_safe_roundtrip() -> None:
    service = SessionService(InMemorySessionStore())
    session, execution = await _running_execution(service)
    arguments = {
        "url": "https://private.example/a",
        "authorization": "Bearer secret-value",
        "page": 1,
    }

    first = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments=arguments,
        effect_scope=_scope(),
        trace_id="trace-1",
    )
    second = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-2",
        tool_name="http.fetch",
        round_no=1,
        arguments=arguments,
        effect_scope=_scope(),
        trace_id="trace-1",
    )

    assert first.request_id.startswith("effect-req-")
    assert first.request_id != second.request_id
    assert first.intent_digest == second.intent_digest
    assert first.status is EffectRequestStatus.PREPARED
    assert first.redacted_projection["arguments"] == {
        "url": "<redacted-url>",
        "authorization": "<redacted>",
        "page": 1,
    }
    stored = await service.get_session(session.id)
    serialized = stored.model_dump_json()
    assert "secret-value" not in serialized
    assert "private.example" not in serialized
    assert set(stored.effect_requests) == {first.request_id, second.request_id}


async def test_existing_request_is_lookup_only_and_unknown_cross_session_or_mismatch_is_zero_mutation() -> None:
    service = SessionService(InMemorySessionStore())
    session, execution = await _running_execution(service)
    existing = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
    )
    other_session, other_execution = await _running_execution(service)
    other_request = await service.prepare_effect_request(
        other_session.id,
        other_execution.id,
        tool_call_id="other-call",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
    )
    before = await service.get_session(session.id)

    same = await service.prepare_effect_request(
        session.id,
        execution.id,
        request_id=existing.request_id,
        tool_call_id="redelivery-call",
        tool_name="http.fetch",
        round_no=2,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
    )
    assert same == existing

    for unknown_id in ("effect-req-caller-made", other_request.request_id):
        with pytest.raises(EffectRequestError, match="not found"):
            await service.prepare_effect_request(
                session.id,
                execution.id,
                request_id=unknown_id,
                tool_call_id="call-2",
                tool_name="http.fetch",
                round_no=1,
                arguments={"url": "https://example.test/a"},
                effect_scope=_scope(),
            )
    with pytest.raises(EffectRequestError, match="intent digest mismatch"):
        await service.prepare_effect_request(
            session.id,
            execution.id,
            request_id=existing.request_id,
            tool_call_id="call-2",
            tool_name="http.fetch",
            round_no=1,
            arguments={"url": "https://example.test/b"},
            effect_scope=_scope(),
        )

    after = await service.get_session(session.id)
    assert after.version == before.version
    assert after.effect_requests == before.effect_requests


async def test_terminal_redelivery_requires_real_same_node_execution() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_two_node_blueprint(), orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "work")
    original_execution = await service.start_node_execution(
        session.id,
        "work",
        harness_id="effect-request-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
    )
    leased = await service.grant_execution_lease(
        session.id,
        "work",
        original_execution.id,
        owner="worker-1",
        ttl_seconds=1,
        lease_token="lease-1",
    )
    request = await service.prepare_effect_request(
        session.id,
        original_execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
        lease_token=leased.lease_token,
    )
    await service.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=original_execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        lease_token=leased.lease_token,
    )
    await service.complete_effect_request(
        session.id,
        request.request_id,
        execution_id=original_execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        is_error=False,
        result_content='{"success": true}',
    )

    await service.start_node(session.id, "other")
    other_execution = await service.start_node_execution(
        session.id,
        "other",
        harness_id="effect-request-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
    )
    before_rejections = await service.get_session(session.id)
    for invalid_execution_id, message in (
        (other_execution.id, "belongs to node"),
        ("attempt-ghost", "not found"),
    ):
        with pytest.raises(EffectRequestError, match=message):
            await service.prepare_effect_request(
                session.id,
                invalid_execution_id,
                request_id=request.request_id,
                tool_call_id="call-redelivery",
                tool_name="http.fetch",
                round_no=2,
                arguments={"url": "https://example.test/a"},
                effect_scope=_scope(),
            )
    after_rejections = await service.get_session(session.id)
    assert after_rejections == before_rejections

    assert leased.lease_expires_at is not None
    await service.recover_expired_node_executions(
        session.id,
        as_of=leased.lease_expires_at + timedelta(seconds=1),
    )
    await service.start_node(session.id, "work")
    replacement_execution = await service.start_node_execution(
        session.id,
        "work",
        harness_id="effect-request-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
    )
    redelivered = await service.prepare_effect_request(
        session.id,
        replacement_execution.id,
        request_id=request.request_id,
        tool_call_id="call-redelivery",
        tool_name="http.fetch",
        round_no=2,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
    )

    assert redelivered.status is EffectRequestStatus.SUCCEEDED
    assert redelivered.execution_id == original_execution.id
    stored = await service.get_session(session.id)
    assert len(stored.effect_requests) == 1
    assert len(stored.nodes["work"].attempts[0].tool_executions) == 1
    assert stored.nodes["work"].attempts[1].tool_executions == []


async def test_dispatch_and_complete_enforce_state_digest_and_tool_execution_link() -> None:
    service = SessionService(InMemorySessionStore())
    session, execution = await _running_execution(service)
    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a", "token": "raw-token"},
        effect_scope=_scope(),
    )

    with pytest.raises(EffectRequestError, match="intent digest mismatch"):
        await service.mark_effect_request_dispatched(
            session.id,
            request.request_id,
            execution_id=execution.id,
            tool_call_id="call-1",
            intent_digest="sha256:wrong",
        )
    dispatched = await service.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        metadata={"registered": True},
    )
    assert dispatched.status is EffectRequestStatus.DISPATCHED
    stored = await service.get_session(session.id)
    ledger = stored.nodes["work"].latest_attempt().tool_executions
    assert len(ledger) == 1
    assert ledger[0].effect_request_id == request.request_id
    assert ledger[0].status is ToolExecutionStatus.STARTED
    assert "raw-token" not in stored.model_dump_json()

    with pytest.raises(EffectRequestError, match="cannot dispatch"):
        await service.mark_effect_request_dispatched(
            session.id,
            request.request_id,
            execution_id=execution.id,
            tool_call_id="call-1",
            intent_digest=request.intent_digest,
        )

    completed = await service.complete_effect_request(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        is_error=False,
        result_content='{"success": true}',
        result_preview={"content_preview": "ok", "content_json": True},
        content_length=17,
    )
    assert completed.status is EffectRequestStatus.SUCCEEDED
    stored = await service.get_session(session.id)
    assert stored.nodes["work"].latest_attempt().tool_executions[0].status is (
        ToolExecutionStatus.SUCCEEDED
    )
    with pytest.raises(EffectRequestError, match="cannot complete"):
        await service.complete_effect_request(
            session.id,
            request.request_id,
            execution_id=execution.id,
            tool_call_id="call-1",
            intent_digest=request.intent_digest,
            is_error=False,
            result_content="duplicate",
        )


async def test_expired_execution_marks_dispatched_request_unknown_and_sqlite_roundtrips(
    tmp_path,
) -> None:
    path = tmp_path / "sessions.sqlite"
    service = SessionService(SqliteSessionStore(path))
    session, execution = await _running_execution(
        service,
        lease_mode=ExecutionLeaseMode.LEASED,
    )
    leased = await service.grant_execution_lease(
        session.id,
        "work",
        execution.id,
        owner="worker-1",
        ttl_seconds=1,
        lease_token="lease-1",
    )
    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
        lease_token=leased.lease_token,
    )
    await service.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        lease_token=leased.lease_token,
    )
    assert leased.lease_expires_at is not None

    recovered = await service.recover_expired_node_executions(
        session.id,
        as_of=leased.lease_expires_at + timedelta(seconds=1),
    )
    assert len(recovered) == 1
    restarted = SessionService(SqliteSessionStore(path))
    stored = await restarted.get_session(session.id)
    assert stored.effect_requests[request.request_id].status is EffectRequestStatus.UNKNOWN
    assert stored.nodes["work"].attempts[0].tool_executions[0].status is (
        ToolExecutionStatus.UNKNOWN
    )


async def test_strict_intent_digest_rejects_ambiguous_values_without_mutation() -> None:
    service = SessionService(InMemorySessionStore())
    session, execution = await _running_execution(service)
    before = await service.get_session(session.id)

    for invalid in (
        {"items": {"unordered"}},
        {"value": float("nan")},
        {"data": b"bytes"},
        {"custom": object()},
    ):
        with pytest.raises(EffectRequestError, match="canonical JSON"):
            await service.prepare_effect_request(
                session.id,
                execution.id,
                tool_call_id="bad-call",
                tool_name="probe",
                round_no=1,
                arguments=invalid,
                effect_scope=_scope(),
            )

    after = await service.get_session(session.id)
    assert after.version == before.version
    assert after.effect_requests == {}


class _FailNextPutStore:
    def __init__(self) -> None:
        self.inner = InMemorySessionStore()
        self.fail_next = False

    async def put(self, session) -> None:
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("simulated durable write failure")
        await self.inner.put(session)

    async def get(self, session_id):
        return await self.inner.get(session_id)

    async def delete(self, session_id):
        await self.inner.delete(session_id)

    async def all_ids(self):
        return await self.inner.all_ids()


async def test_dispatch_persistence_failure_keeps_prepared_and_creates_no_tool_ledger() -> None:
    store = _FailNextPutStore()
    service = SessionService(cast(SessionStore, store))
    session, execution = await _running_execution(service)
    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
    )
    store.fail_next = True

    with pytest.raises(RuntimeError, match="durable write failure"):
        await service.mark_effect_request_dispatched(
            session.id,
            request.request_id,
            execution_id=execution.id,
            tool_call_id="call-1",
            intent_digest=request.intent_digest,
        )

    stored = await service.get_session(session.id)
    assert stored.effect_requests[request.request_id].status is EffectRequestStatus.PREPARED
    assert stored.nodes["work"].latest_attempt().tool_executions == []
