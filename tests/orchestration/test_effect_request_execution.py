"""Production AgentToolLoop coverage for S2B effect-request identity."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

from hydramind.control import (
    ControlPlane,
    EffectRequestScope,
    EffectRequestStatus,
    ExecutionLeaseMode,
    InMemorySessionStore,
    SessionService,
    SessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.harness import InvocationResult, StopReason, ToolCall
from hydramind.observability import ObservationEventKind
from hydramind.orchestration.agent_tools import (
    AgentToolLoop,
    EffectRequestRedeliveryRef,
)
from hydramind.tools import (
    ToolContext,
    ToolExecutionResult,
    ToolPolicy,
    ToolRegistry,
    ToolRiskClass,
)


async def _noop_emit(
    _kind: ObservationEventKind,
    **_kwargs: Any,
) -> None:
    return None


async def _unused_invoke(**_kwargs: Any) -> InvocationResult:
    return InvocationResult(
        provider_id="effect-test",
        content="",
        stop_reason=StopReason.END_TURN,
    )


async def _runtime(
    handler,
    *,
    store: SessionStore | None = None,
    lease_mode: ExecutionLeaseMode = ExecutionLeaseMode.NO_LEASE,
):
    service = SessionService(store or InMemorySessionStore())
    control = ControlPlane(service)
    session = await service.create_session(
        WorkflowBlueprint(
            name="effect-production-test",
            nodes=(WorkflowNodeSpec(key="work", role="writer"),),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "work")
    execution = await service.start_node_execution(
        session.id,
        "work",
        harness_id="effect-loop-test",
        lease_mode=lease_mode,
        trace_id="trace-effect",
    )
    registry = ToolRegistry(
        default_context=ToolContext(
            node_key="work",
            role="writer",
            dry_run=False,
            network_access=True,
        )
    )
    registry.register_function(
        name="external.send",
        description="send one external request",
        input_schema={"type": "object", "additionalProperties": True},
        handler=handler,
        policy=ToolPolicy(risk_class=ToolRiskClass.EXTERNAL_CALL),
    )
    loop = AgentToolLoop(
        control=control,
        tool_runner=registry,
        emit_trace=_noop_emit,
        invoke_model=_unused_invoke,
        max_tool_rounds=2,
    )
    return service, control, registry, loop, session, execution


async def _execute(
    loop: AgentToolLoop,
    registry: ToolRegistry,
    session_id: str,
    execution_id: str,
    calls: tuple[ToolCall, ...],
    *,
    round_no: int = 1,
    redeliveries: tuple[EffectRequestRedeliveryRef, ...] = (),
):
    return await loop.execute_tool_round(
        session_id=session_id,
        node_key="work",
        execution_id=execution_id,
        trace_id="trace-effect",
        tool_calls=calls,
        round_no=round_no,
        tools=registry.specs_for(),
        agent_role="writer",
        tool_context=registry.context_for_node("work", "writer"),
        origin=None,
        effect_request_redeliveries=redeliveries,
    )


async def test_identical_new_calls_and_url_secret_variants_all_execute() -> None:
    seen: list[int] = []

    async def handler(_args, _context):
        seen.append(len(seen) + 1)
        return ToolExecutionResult.ok({"sequence": seen[-1]})

    service, _, registry, loop, session, execution = await _runtime(handler)
    first_args = {
        "url": "https://private.example/a",
        "authorization": "Bearer secret-a",
        "page": 1,
    }
    calls = (
        ToolCall(id="call-1", name="external.send", arguments=first_args),
        ToolCall(id="call-2", name="external.send", arguments=dict(first_args)),
        ToolCall(
            id="call-3",
            name="external.send",
            arguments={
                "url": "https://other.example/b",
                "authorization": "Bearer secret-b",
                "page": 1,
            },
        ),
    )

    results = await _execute(loop, registry, session.id, execution.id, calls)

    assert seen == [1, 2, 3]
    assert len({item.content for item in results}) == 3
    stored = await service.get_session(session.id)
    requests = list(stored.effect_requests.values())
    assert len({item.request_id for item in requests}) == 3
    assert {item.effect_request_id for item in results} == {
        item.request_id for item in requests
    }
    assert requests[0].intent_digest == requests[1].intent_digest
    assert requests[0].intent_digest != requests[2].intent_digest
    assert all(item.status is EffectRequestStatus.SUCCEEDED for item in requests)
    serialized = stored.model_dump_json()
    assert "private.example" not in serialized
    assert "other.example" not in serialized
    assert "secret-a" not in serialized
    assert "secret-b" not in serialized


async def test_repeated_provider_call_id_does_not_merge_distinct_requests() -> None:
    seen: list[int] = []

    async def handler(_args, _context):
        seen.append(len(seen) + 1)
        return ToolExecutionResult.ok({"sequence": seen[-1]})

    service, _, registry, loop, session, execution = await _runtime(handler)
    calls = (
        ToolCall(
            id="provider-reused-id",
            name="external.send",
            arguments={"url": "https://example.test/a"},
        ),
        ToolCall(
            id="provider-reused-id",
            name="external.send",
            arguments={"url": "https://example.test/a"},
        ),
    )

    results = await _execute(loop, registry, session.id, execution.id, calls)

    assert seen == [1, 2]
    assert [item.tool_call_id for item in results] == [
        "provider-reused-id",
        "provider-reused-id",
    ]
    stored = await service.get_session(session.id)
    requests = list(stored.effect_requests.values())
    ledger = stored.nodes["work"].latest_attempt().tool_executions
    assert len(requests) == 2
    assert len(ledger) == 2
    assert requests[0].request_id != requests[1].request_id
    assert ledger[0].effect_request_id != ledger[1].effect_request_id
    assert {item.effect_request_id for item in ledger} == {
        item.request_id for item in requests
    }


async def test_redelivery_refs_are_occurrence_and_round_scoped() -> None:
    count = 0

    async def handler(_args, _context):
        nonlocal count
        count += 1
        return ToolExecutionResult.ok({"sequence": count})

    service, _, registry, loop, session, execution = await _runtime(handler)
    original = ToolCall(
        id="provider-reused-id",
        name="external.send",
        arguments={"url": "https://example.test/a"},
    )
    original_result = (
        await _execute(loop, registry, session.id, execution.id, (original,))
    )[0]
    request = next(iter((await service.get_session(session.id)).effect_requests.values()))
    assert original_result.effect_request_id == request.request_id
    redeliveries = (
        EffectRequestRedeliveryRef(
            round_no=2,
            call_index=0,
            tool_call_id="provider-reused-id",
            request_id=request.request_id,
        ),
    )
    duplicate_ids = (original, original.model_copy(deep=True))

    mixed_results = await _execute(
        loop,
        registry,
        session.id,
        execution.id,
        duplicate_ids,
        round_no=2,
        redeliveries=redeliveries,
    )
    stale_round_result = await _execute(
        loop,
        registry,
        session.id,
        execution.id,
        (original,),
        round_no=3,
        redeliveries=redeliveries,
    )

    assert count == 3
    assert mixed_results[0].content == original_result.content
    assert mixed_results[0].effect_request_id == request.request_id
    assert mixed_results[1].effect_request_id != request.request_id
    assert stale_round_result[0].effect_request_id not in {
        request.request_id,
        mixed_results[1].effect_request_id,
    }
    assert mixed_results[1].content != original_result.content
    assert stale_round_result[0].content not in {
        original_result.content,
        mixed_results[1].content,
    }
    stored = await service.get_session(session.id)
    assert len(stored.effect_requests) == 3
    assert len(stored.nodes["work"].latest_attempt().tool_executions) == 3


async def test_explicit_same_request_id_reuses_only_its_success() -> None:
    count = 0

    async def handler(_args, _context):
        nonlocal count
        count += 1
        return ToolExecutionResult.ok({"sequence": count})

    service, _, registry, loop, session, execution = await _runtime(handler)
    first = ToolCall(
        id="call-1",
        name="external.send",
        arguments={"url": "https://example.test/a"},
    )
    first_result = (
        await _execute(loop, registry, session.id, execution.id, (first,))
    )[0]
    stored = await service.get_session(session.id)
    request = next(iter(stored.effect_requests.values()))
    redelivery = first.model_copy(update={"id": "call-redelivery"})

    second_result = (
        await _execute(
            loop,
            registry,
            session.id,
            execution.id,
            (redelivery,),
            redeliveries=(
                EffectRequestRedeliveryRef(
                    round_no=1,
                    call_index=0,
                    tool_call_id=redelivery.id,
                    request_id=request.request_id,
                ),
            ),
        )
    )[0]

    assert count == 1
    assert second_result.tool_call_id == "call-redelivery"
    assert second_result.content == first_result.content
    assert second_result.is_error is False
    assert first_result.effect_request_id == request.request_id
    assert second_result.effect_request_id == request.request_id
    stored = await service.get_session(session.id)
    assert len(stored.effect_requests) == 1
    assert len(stored.nodes["work"].latest_attempt().tool_executions) == 1


async def test_explicit_failed_and_unknown_requests_fail_closed_without_handler() -> None:
    failed_count = 0

    async def failing_handler(_args, _context):
        nonlocal failed_count
        failed_count += 1
        return ToolExecutionResult.fail("provider rejected request")

    service, _, registry, loop, session, execution = await _runtime(failing_handler)
    failed_call = ToolCall(
        id="call-failed",
        name="external.send",
        arguments={"url": "https://example.test/fail"},
    )
    first_failed = (
        await _execute(loop, registry, session.id, execution.id, (failed_call,))
    )[0]
    failed_request = next(iter((await service.get_session(session.id)).effect_requests.values()))
    failed_redelivery = failed_call.model_copy(update={"id": "call-failed-again"})
    second_failed = (
        await _execute(
            loop,
            registry,
            session.id,
            execution.id,
            (failed_redelivery,),
            redeliveries=(
                EffectRequestRedeliveryRef(
                    round_no=1,
                    call_index=0,
                    tool_call_id=failed_redelivery.id,
                    request_id=failed_request.request_id,
                ),
            ),
        )
    )[0]
    assert first_failed.is_error is True
    assert second_failed.is_error is True
    assert first_failed.effect_request_id == failed_request.request_id
    assert second_failed.effect_request_id == failed_request.request_id
    assert failed_count == 1

    unknown_count = 0

    async def unknown_handler(_args, _context):
        nonlocal unknown_count
        unknown_count += 1
        return ToolExecutionResult.ok({"unexpected": True})

    service, control, registry, loop, session, execution = await _runtime(
        unknown_handler,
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
    call = ToolCall(
        id="call-unknown",
        name="external.send",
        arguments={"url": "https://example.test/unknown"},
    )
    metadata = registry.tool_execution_metadata(
        call,
        context=registry.context_for_node("work", "writer"),
    )
    request = await control.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id=call.id,
        tool_name=call.name,
        round_no=1,
        arguments=call.arguments,
        effect_scope=EffectRequestScope(
            risk_class=metadata.risk_class,
            side_effect_class=metadata.side_effect_class,
            idempotency_scope=metadata.idempotency_scope or "unknown",
        ),
    )
    await control.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id=call.id,
        intent_digest=request.intent_digest,
    )
    assert leased.lease_expires_at is not None
    await service.recover_expired_node_executions(
        session.id,
        as_of=leased.lease_expires_at + timedelta(seconds=1),
    )
    redelivery = call.model_copy(update={"id": "call-unknown-again"})
    unknown_result = (
        await _execute(
            loop,
            registry,
            session.id,
            execution.id,
            (redelivery,),
            redeliveries=(
                EffectRequestRedeliveryRef(
                    round_no=1,
                    call_index=0,
                    tool_call_id=redelivery.id,
                    request_id=request.request_id,
                ),
            ),
        )
    )[0]
    assert unknown_result.is_error is True
    assert "unknown" in unknown_result.content
    assert unknown_result.effect_request_id == request.request_id
    assert unknown_count == 0


class _RejectDispatchedStore:
    def __init__(self) -> None:
        self.inner = InMemorySessionStore()

    async def put(self, session) -> None:
        if any(
            request.status is EffectRequestStatus.DISPATCHED
            for request in session.effect_requests.values()
        ):
            raise RuntimeError("simulated dispatch persistence failure")
        await self.inner.put(session)

    async def get(self, session_id):
        return await self.inner.get(session_id)

    async def delete(self, session_id):
        await self.inner.delete(session_id)

    async def all_ids(self):
        return await self.inner.all_ids()


async def test_dispatch_persistence_failure_happens_before_handler() -> None:
    count = 0

    async def handler(_args, _context):
        nonlocal count
        count += 1
        return ToolExecutionResult.ok({"unexpected": True})

    store = _RejectDispatchedStore()
    service, _, registry, loop, session, execution = await _runtime(
        handler,
        store=cast(SessionStore, store),
    )
    call = ToolCall(
        id="call-1",
        name="external.send",
        arguments={"url": "https://example.test/a"},
    )

    try:
        await _execute(loop, registry, session.id, execution.id, (call,))
    except RuntimeError as exc:
        assert "dispatch persistence failure" in str(exc)
    else:
        raise AssertionError("dispatch persistence failure must propagate")

    assert count == 0
    stored = await service.get_session(session.id)
    request = next(iter(stored.effect_requests.values()))
    assert request.status is EffectRequestStatus.PREPARED
    assert stored.nodes["work"].latest_attempt().tool_executions == []
