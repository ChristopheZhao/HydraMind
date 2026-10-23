"""WP2a: a runtime error in an episode aborts the execution and propagates.

ADR-0015 D6: an exception is never rewritten into an episode result. Control
aborts the execution exactly as lease-expiry recovery would (attempt ABORTED,
node QUEUED, effects UNKNOWN, leases released) and the error reaches the caller.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    AttemptStatus,
    CheckStatus,
    ControlPlane,
    EffectRequestScope,
    EffectRequestStatus,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    GateDisposition,
    GatePolicyMode,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    SessionStore,
    SqliteSessionStore,
    ToolExecutionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_contracts import GateEvaluatorResult
from hydramind.control.interaction_state import InteractionStatus, TurnStatus
from hydramind.control.session_execution import ExecutionLeaseError
from hydramind.control.states import SessionOrchestration
from hydramind.control.store import SessionStoreConflictError
from hydramind.gating import GateContract, GateRegistry
from hydramind.harness import (
    Message,
    ProviderFailure,
    ProviderFailureKind,
    ProviderInvocationError,
)
from hydramind.harness.base import InvocationResult
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    HydraMindExecutionHarness,
)
from hydramind.queue import InMemoryQueueAdapter
from hydramind.runtime_worker import QueueExecutionHost, WorkerDeliveryAction
from hydramind.testing import MockProvider, ScriptedTurn
from tests.orchestration.plan001_wp0r_support import (
    NODE_KEY,
    ORCHESTRATOR,
    TEAM_AUTONOMOUS,
    WORKER_A,
    assignment,
    blueprint,
    conclude,
    hub_team,
    open_hub_session,
    run_attempt,
)


class _FailingProvider(MockProvider):
    """Raises the queued errors first, then answers from its script."""

    def __init__(self, errors: list[Exception], *, scripted: list[ScriptedTurn]) -> None:
        super().__init__(scripted=scripted)
        self.errors = errors

    async def complete(self, messages: list[Message], **kwargs: Any) -> InvocationResult:
        if self.errors:
            raise self.errors.pop(0)
        return await super().complete(messages, **kwargs)


def _provider_error(*, retryable: bool) -> ProviderInvocationError:
    return ProviderInvocationError(
        ProviderFailure(
            provider="synthetic",
            kind=ProviderFailureKind.TIMEOUT,
            safe_message="model service timed out",
            retryable=retryable,
        )
    )


def _workflow() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="runtime-error-abort",
        nodes=(
            WorkflowNodeSpec(key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY),
        ),
    )


def _wire(
    provider: MockProvider, store: SessionStore | None = None
) -> tuple[OrchestratorAgent, SessionService, ListObserver]:
    observer = ListObserver()
    service = SessionService(store or InMemorySessionStore(), emitter=Emitter([observer]))
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    return OrchestratorAgent(provider, control, _workflow()), service, observer


ERRORS = {
    "runtime": lambda: RuntimeError("code defect"),
    "provider-retryable": lambda: _provider_error(retryable=True),
    "provider-nonretryable": lambda: _provider_error(retryable=False),
    "lease": lambda: ExecutionLeaseError("lease lost"),
    "store-conflict": lambda: SessionStoreConflictError("concurrent write"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [None, "worker-1"], ids=["no-lease", "leased"])
@pytest.mark.parametrize("error_kind", list(ERRORS))
async def test_runtime_error_propagates_and_aborts_the_execution(
    error_kind: str, owner: str | None
) -> None:
    injected = ERRORS[error_kind]()
    provider = _FailingProvider([injected], scripted=[ScriptedTurn(content='{"done": true}')])
    agent, service, _ = _wire(provider)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    with pytest.raises(type(injected)) as excinfo:
        await agent.run_session(session.id, execution_owner=owner)

    assert excinfo.value is injected
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.RUNNING
    assert stored.error_message is None
    assert stored.decisions == []
    node = stored.nodes["work"]
    assert node.status is NodeStatus.QUEUED
    assert node.gates == []
    attempt = node.latest_attempt()
    assert attempt is not None
    assert attempt.status is AttemptStatus.ABORTED
    assert attempt.admitted_outcome is None
    assert attempt.committed_gate_result is None
    assert attempt.transition_authorizations == []
    assert attempt.lease_token is None and attempt.lease_owner is None
    assert attempt.lease_expires_at is None

    # No lease expiry to wait for: the very next run re-executes the node.
    decision = await agent.run_session(session.id, execution_owner=owner)
    assert decision.kind is RuntimeDecisionKind.COMPLETE
    completed = await service.get_session(session.id)
    assert completed.status is SessionStatus.COMPLETED
    assert [item.status for item in completed.nodes["work"].attempts] == [
        AttemptStatus.ABORTED,
        AttemptStatus.SUCCEEDED,
    ]


@pytest.mark.asyncio
async def test_abort_of_a_finished_execution_is_a_noop() -> None:
    provider = _FailingProvider(
        [RuntimeError("code defect")], scripted=[ScriptedTurn(content='{"done": true}')]
    )
    agent, service, observer = _wire(provider)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError):
        await agent.run_session(session.id, execution_owner="worker-1")
    before = await service.get_session(session.id)
    attempt = before.nodes["work"].latest_attempt()
    assert attempt is not None
    aborted_events = [
        event for event in observer.events if event.kind is ObservationEventKind.NODE_EXECUTION_ABORTED
    ]
    assert len(aborted_events) == 1

    again = await service.abort_node_execution(
        session.id, attempt.id, lease_token=None, reason="duplicate"
    )

    assert again is None
    assert (await service.get_session(session.id)).version == before.version
    assert [
        event for event in observer.events if event.kind is ObservationEventKind.NODE_EXECUTION_ABORTED
    ] == aborted_events


def _scope() -> EffectRequestScope:
    return EffectRequestScope(
        risk_class="external_call",
        side_effect_class="external_request",
        idempotency_scope="external_provider",
    )


async def _leased_execution_with_dispatched_effect(service: SessionService) -> tuple[str, str, str]:
    session = await service.create_session(
        _workflow(), orchestration=SessionOrchestration.DECLARED
    )
    await service.mark_session_running(session.id)
    await service.start_node(session.id, "work")
    execution = await service.start_node_execution(
        session.id,
        "work",
        harness_id="abort-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-1",
    )
    await service.grant_execution_lease(
        session.id, "work", execution.id, owner="worker-1", ttl_seconds=60, lease_token="lease-1"
    )
    request = await service.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="http.fetch",
        round_no=1,
        arguments={"url": "https://example.test/a"},
        effect_scope=_scope(),
    )
    await service.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
    )
    return session.id, execution.id, request.request_id


@pytest.mark.asyncio
async def test_abort_is_equivalent_to_lease_expiry_recovery(tmp_path) -> None:
    aborting = SessionService(SqliteSessionStore(tmp_path / "abort.sqlite"))
    expiring = SessionService(InMemorySessionStore())
    aborted_id, aborted_execution, aborted_request = await _leased_execution_with_dispatched_effect(
        aborting
    )
    expired_id, _, expired_request = await _leased_execution_with_dispatched_effect(expiring)

    with pytest.raises(ExecutionLeaseError, match="token mismatch"):
        await aborting.abort_node_execution(
            aborted_id, aborted_execution, lease_token="other", reason="RuntimeError: boom"
        )
    await aborting.abort_node_execution(
        aborted_id, aborted_execution, lease_token="lease-1", reason="RuntimeError: boom"
    )
    await expiring.recover_expired_node_executions(
        expired_id, as_of=(await expiring.get_session(expired_id)).updated_at + timedelta(hours=1)
    )

    aborted = await SessionService(SqliteSessionStore(tmp_path / "abort.sqlite")).get_session(
        aborted_id
    )
    expired = await expiring.get_session(expired_id)
    for stored, request_id in ((aborted, aborted_request), (expired, expired_request)):
        node = stored.nodes["work"]
        attempt = node.attempts[0]
        assert stored.status is SessionStatus.RUNNING
        assert node.status is NodeStatus.QUEUED
        assert attempt.status is AttemptStatus.ABORTED
        assert attempt.finished_at is not None
        assert (attempt.lease_token, attempt.lease_owner, attempt.lease_expires_at) == (
            None,
            None,
            None,
        )
        assert stored.effect_requests[request_id].status is EffectRequestStatus.UNKNOWN
        assert attempt.tool_executions[0].status is ToolExecutionStatus.UNKNOWN
    assert aborted.nodes["work"].attempts[0].error == "RuntimeError: boom"


@pytest.mark.asyncio
async def test_worker_nacks_a_runtime_error_and_the_redelivery_completes(tmp_path) -> None:
    provider = _FailingProvider(
        [_provider_error(retryable=True)], scripted=[ScriptedTurn(content='{"done": true}')]
    )
    agent, service, _ = _wire(provider, SqliteSessionStore(tmp_path / "sessions.sqlite"))
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter()
    await queue.enqueue(session.id)
    host = QueueExecutionHost(queue=queue, orchestrator=agent, worker_id="worker-1")

    first = await host.run_once()

    assert first.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert first.error_type == "ProviderInvocationError"
    between = await service.get_session(session.id)
    assert between.status is SessionStatus.RUNNING
    assert between.nodes["work"].status is NodeStatus.QUEUED

    second = await host.run_once()

    assert second.delivery_action is WorkerDeliveryAction.ACK
    completed = await service.get_session(session.id)
    assert completed.status is SessionStatus.COMPLETED
    assert all(
        item.status is not SessionStatus.FAILED for item in (between, completed)
    )


@pytest.mark.asyncio
async def test_persistent_runtime_error_dead_letters_without_a_fabricated_terminal() -> None:
    provider = _FailingProvider(
        [_provider_error(retryable=True) for _ in range(3)],
        scripted=[ScriptedTurn(content='{"done": true}')],
    )
    agent, service, _ = _wire(provider)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter(max_delivery_attempts=2)
    await queue.enqueue(session.id)
    host = QueueExecutionHost(queue=queue, orchestrator=agent, worker_id="worker-1")

    results = [await host.run_once(timeout=0) for _ in range(3)]

    assert [item.delivery_action for item in results] == [
        WorkerDeliveryAction.NACK_RETRY,
        WorkerDeliveryAction.NACK_RETRY,
        WorkerDeliveryAction.IDLE,
    ]
    assert len(await queue.dead_letters()) == 1
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.RUNNING
    assert stored.nodes["work"].status is NodeStatus.QUEUED
    assert [item.status for item in stored.nodes["work"].attempts] == [
        AttemptStatus.ABORTED,
        AttemptStatus.ABORTED,
    ]


def _explode(_messages: list[Message]) -> str:
    raise RuntimeError("model service timed out")


@pytest.mark.asyncio
@pytest.mark.parametrize("owners", [(None, None), ("attempt-1", "attempt-2")], ids=["no-lease", "leased"])
async def test_team_member_runtime_error_resumes_on_the_next_attempt(
    owners: tuple[str | None, str | None],
) -> None:
    hub = await open_hub_session(hub_team(TEAM_AUTONOMOUS))

    first = await run_attempt(
        hub,
        script={ORCHESTRATOR: [assignment(WORKER_A)], WORKER_A: [_explode]},
        owner=owners[0],
    )

    assert first.error is None and first.decision is None
    assert str(first.runtime_error) == "model service timed out"
    assert await hub.node_status() is NodeStatus.QUEUED
    interaction = await hub.interaction()
    assert interaction is not None
    assert interaction.status is InteractionStatus.RUNNING
    assert interaction.error is None
    worker_turn = interaction.turn_by_index(1)
    assert worker_turn is not None
    assert worker_turn.status is TurnStatus.PENDING
    assert worker_turn.turn_lease_token is None
    assert interaction.recovered_from_turn_index == 1

    resumed = await run_attempt(hub, script={ORCHESTRATOR: [conclude()]}, owner=owners[1])

    assert resumed.error is None and resumed.runtime_error is None
    assert resumed.decision is not None
    assert resumed.decision.kind is RuntimeDecisionKind.COMPLETE
    assert resumed.log.model_actors() == (WORKER_A, ORCHESTRATOR)
    completed = await hub.interaction()
    assert completed is not None and completed.status is InteractionStatus.COMPLETED


class _RefusedChildHarness(HydraMindExecutionHarness):
    """Every child episode returns a failure, so Control records its turn unauthorized."""

    async def run_episode(self, request: ExecutionEpisodeRequest) -> ExecutionEpisodeOutcome:
        if request.delegation is None:
            return await super().run_episode(request)
        report = AgentReport(
            node_key=request.node_key,
            agent_id=request.agent_role,
            harness_id=self.name,
            execution_id=request.execution_id,
            trace_id=request.trace_id,
            lease_token=request.lease_token,
            error="child gave up",
        )
        return ExecutionEpisodeOutcome(
            session_id=request.session.id,
            node_key=request.node_key,
            execution_id=request.execution_id,
            trace_id=request.trace_id,
            harness_id=self.name,
            lease_token=request.lease_token,
            report=report,
            failure=FailureCategory.UNKNOWN,
            proposed_transitions=(
                ProposedStateTransition(
                    node_key=request.node_key, kind=ProposedTransitionKind.FAIL
                ),
            ),
        )


@pytest.mark.asyncio
async def test_recorded_child_refusal_ends_the_node_once_without_retry() -> None:
    # A recorded child refusal is an execution result: a FAIL proposal the gate
    # authorizes; in this declared session the failed node ends the session.
    # Never an abort that redelivery would turn into a conflict.
    hub = await open_hub_session(hub_team(TEAM_AUTONOMOUS))
    agent = OrchestratorAgent(
        MockProvider(scripted=[ScriptedTurn(content=assignment(WORKER_A))]),
        hub.control,
        blueprint(hub.team),
        execution_harness_factory=lambda deps: _RefusedChildHarness(
            node_invoker=deps.node_invoker
        ),
    )
    queue = InMemoryQueueAdapter(max_delivery_attempts=3)
    await queue.enqueue(hub.session_id)
    host = QueueExecutionHost(queue=queue, orchestrator=agent, worker_id="worker-1")

    first = await host.run_once(timeout=0)
    second = await host.run_once(timeout=0)

    assert first.delivery_action is WorkerDeliveryAction.ACK
    assert first.decision_kind == RuntimeDecisionKind.FAIL.value
    assert second.delivery_action is WorkerDeliveryAction.IDLE
    assert await queue.dead_letters() == ()
    stored = await hub.service.get_session(hub.session_id)
    assert stored.status is SessionStatus.FAILED
    node = stored.nodes[NODE_KEY]
    assert node.status is NodeStatus.FAILED
    assert len(node.attempts) == 1
    outcome = node.attempts[0].admitted_outcome
    assert outcome is not None
    assert outcome.failure is FailureCategory.NONE
    assert outcome.report.error is None
    [proposal] = outcome.proposed_transitions
    assert proposal.kind is ProposedTransitionKind.FAIL
    assert "was not authorized" in proposal.reason
    gate_result = node.attempts[0].committed_gate_result
    assert gate_result is not None
    assert gate_result.disposition is GateDisposition.AUTHORIZE_PROPOSAL
    assert "was not authorized" in (stored.error_message or "")
    interaction = await hub.interaction()
    assert interaction is not None and interaction.status is InteractionStatus.FAILED


class _BrokenCheck:
    """A declared check whose evaluator raises on its first ``failures`` evaluations."""

    name = "broken"
    contract = GateContract(ref="test.gate.broken")

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def evaluate(
        self, session: Any, node: Any, outcome: ExecutionEpisodeOutcome
    ) -> GateEvaluatorResult:
        del session, node
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("evaluator defect")
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=self.contract.category,
            status=CheckStatus.PASSED,
            evidence_refs=outcome.trace_event_refs,
            reason_code="passed",
        )


@pytest.mark.asyncio
async def test_gate_evaluator_error_aborts_and_the_redelivery_reruns() -> None:
    registry = GateRegistry((_BrokenCheck(failures=1),), profile_ref="test.gate-profile.broken")
    policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        MockProvider(
            scripted=[ScriptedTurn(content='{"done": 1}'), ScriptedTurn(content='{"done": 2}')]
        ),
        ControlPlane(service, gate_fn=registry.to_gate_fn()),
        WorkflowBlueprint(
            name="broken-evaluator",
            nodes=(WorkflowNodeSpec(key="work", role="worker", gate_policy=policy),),
        ),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter(max_delivery_attempts=3)
    await queue.enqueue(session.id)
    host = QueueExecutionHost(
        queue=queue, orchestrator=agent, worker_id="worker-1", lease_ttl_seconds=300
    )

    first = await host.run_once(timeout=0)

    assert first.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert first.error == "evaluator defect"
    between = await service.get_session(session.id)
    assert between.status is SessionStatus.RUNNING
    node = between.nodes["work"]
    assert node.status is NodeStatus.QUEUED and node.gates == []
    attempt = node.latest_attempt()
    assert attempt is not None
    assert attempt.status is AttemptStatus.ABORTED
    assert attempt.committed_gate_result is None
    assert (attempt.lease_token, attempt.lease_owner, attempt.lease_expires_at) == (
        None,
        None,
        None,
    )

    # The 300s lease is already released: the redelivery re-runs at once.
    second = await host.run_once(timeout=0)

    assert second.delivery_action is WorkerDeliveryAction.ACK
    completed = await service.get_session(session.id)
    assert completed.status is SessionStatus.COMPLETED
    assert [item.status for item in completed.nodes["work"].attempts] == [
        AttemptStatus.ABORTED,
        AttemptStatus.SUCCEEDED,
    ]
    assert await queue.dead_letters() == ()


@pytest.mark.asyncio
async def test_persistent_gate_evaluator_error_dead_letters_without_a_fabricated_terminal() -> None:
    registry = GateRegistry((_BrokenCheck(failures=99),), profile_ref="test.gate-profile.broken")
    policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        MockProvider(scripted=[ScriptedTurn(content='{"done": 1}')]),
        ControlPlane(service, gate_fn=registry.to_gate_fn()),
        WorkflowBlueprint(
            name="always-broken-evaluator",
            nodes=(WorkflowNodeSpec(key="work", role="worker", gate_policy=policy),),
        ),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter(max_delivery_attempts=2)
    await queue.enqueue(session.id)
    host = QueueExecutionHost(
        queue=queue, orchestrator=agent, worker_id="worker-1", lease_ttl_seconds=300
    )

    results = [await host.run_once(timeout=0) for _ in range(3)]

    assert [item.delivery_action for item in results] == [
        WorkerDeliveryAction.NACK_RETRY,
        WorkerDeliveryAction.NACK_RETRY,
        WorkerDeliveryAction.IDLE,
    ]
    assert len(await queue.dead_letters()) == 1
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.RUNNING
    assert stored.nodes["work"].status is NodeStatus.QUEUED
    assert stored.nodes["work"].gates == []
    # Both deliveries re-ran the node (the lease never blocked the second).
    assert [item.status for item in stored.nodes["work"].attempts] == [
        AttemptStatus.ABORTED,
        AttemptStatus.ABORTED,
    ]
