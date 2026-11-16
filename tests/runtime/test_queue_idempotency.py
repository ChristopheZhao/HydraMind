"""S4c — duplicate queue delivery idempotency (PLAN-20260618-001 §6).

Proves the §6 Required Regression Check for durable non-tool effects, while S2B
separately proves that queue re-delivery is not automatically the same tool
effect request:

  (a) tool effect-request lineage,
  (b) memory writes,
  (c) repair counter increments,
  (d) interaction turns.

Layering of idempotency (documented here as the test contract):

* Node-level work is idempotent via ``NodeStatus``/lease: a COMPLETED node is
  never re-selected by ``WorkflowGraph.ready_nodes`` (QUEUED-only), and a live
  lease blocks a concurrent delivery from double-running a node. So a second
  delivery of an already-finished session is a no-op.
* Durable non-tool effects that survive a legitimate node retry are deduped by
  ``processed_idempotency_keys`` plus ``MemoryWriteAuthority``. Tool effects use
  Control-owned ``effect_requests`` instead: only an explicit existing request
  id is redelivery; a newly emitted tool call is a new request even when its
  payload is identical.

All tests use ``MockProvider`` for determinism (replay/plumbing evidence — not
agent acceptance).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import hydramind.control.session_service as session_service_module
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    EffectRequestStatus,
    GoalWorkflowProposal,
    InMemorySessionStore,
    InteractionLogEventKind,
    InteractionLogRecord,
    NodeStatus,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness import InvocationResult
from hydramind.harness.base import StopReason, ToolCall
from hydramind.memory import (
    AgentTurnMemoryObserver,
    EpisodeProjectorObserver,
    InMemoryMemoryStore,
    MemoryScope,
    MemoryWriteAuthority,
)
from hydramind.observability import (
    Emitter,
    ListObserver,
    ObservationEvent,
    ObservationEventKind,
)
from hydramind.orchestration import OrchestratorAgent
from hydramind.queue import InMemoryQueueAdapter
from hydramind.runtime_worker import QueueExecutionHost
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import (
    ToolContext,
    ToolExecutionResult,
    ToolPolicy,
    ToolRegistry,
    ToolRiskClass,
)
from tests.goal_control import goal_execution_profile

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _single_node_workflow() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="idempotency-demo",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _no_gate_fn():
    return GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()


def _write_tool_registry(tmp_path, counter: list[int]) -> ToolRegistry:
    async def write_text(args, context):
        del context
        counter[0] += 1
        return ToolExecutionResult.ok(
            {"path": args["path"], "call_count": counter[0]}
        )

    tools = ToolRegistry(
        default_context=ToolContext(artifact_root=tmp_path, dry_run=False)
    )
    tools.register_function(
        name="artifact.write_text",
        description="write text",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        handler=write_text,
        policy=ToolPolicy(risk_class=ToolRiskClass.WRITE_ARTIFACT),
    )
    return tools


def _write_turn() -> ScriptedTurn:
    return ScriptedTurn(
        content="",
        tool_calls=(
            ToolCall(
                id="tool-1",
                name="artifact.write_text",
                arguments={"path": "out.txt", "content": "ok"},
            ),
        ),
        stop_reason=StopReason.TOOL_USE,
    )


# --------------------------------------------------------------------------- #
# (whole-session) duplicate delivery is a no-op once terminal
# --------------------------------------------------------------------------- #


async def test_duplicate_session_delivery_does_not_rerun_completed_node(
    tmp_path,
) -> None:
    """Delivering the SAME session_id twice does not re-run a COMPLETED node.

    Node-level idempotency via NodeStatus: the second delivery finds the session
    terminal / the node COMPLETED and runs no tool a second time.
    """

    counter = [0]
    tools = _write_tool_registry(tmp_path, counter)
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=MockProvider(
            scripted=[_write_turn(), ScriptedTurn(content='{"done": true}')]
        ),
        control=ControlPlane(service, gate_fn=_no_gate_fn()),
        workflow=_single_node_workflow(),
        tool_provider=tools,
        tool_runner=tools,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter()
    # Enqueue the SAME session id twice (duplicate delivery).
    await queue.enqueue(session.id)
    await queue.enqueue(session.id)

    host = QueueExecutionHost(queue=queue, orchestrator=agent, worker_id="w1")
    first = await host.run_once()
    second = await host.run_once()

    assert first.status == "completed"
    assert second.status == "completed"
    # Tool side effect ran exactly once across both deliveries.
    assert counter[0] == 1
    refreshed = await service.get_session(session.id)
    assert refreshed.status is SessionStatus.COMPLETED
    assert refreshed.nodes["work"].status is NodeStatus.COMPLETED
    # The node ran exactly one attempt (the second delivery added none).
    assert len(refreshed.nodes["work"].attempts) == 1


# --------------------------------------------------------------------------- #
# (a) tool side effects — durable cross-delivery dedupe on node retry
# --------------------------------------------------------------------------- #


class _SimulatedWorkerCrash(BaseException):
    """A process-death-like signal that bypasses ``run_session``'s ``except
    Exception`` handler, leaving the attempt RUNNING with a live lease (as a real
    worker crash would) so lease-expiry recovery can re-deliver it."""


class _CrashAfterFirstToolProvider(MockProvider):
    """Runs the tool on attempt 1, then crashes before the node completes.

    Attempt 1: returns the tool-call turn (tool side effect commits), then the
    next model call RAISES — simulating a worker crash AFTER a side effect but
    BEFORE the node was marked COMPLETED. Attempt 2 (the re-delivery) returns the
    SAME tool-call turn again, then a normal completion turn.
    """

    def __init__(self) -> None:
        super().__init__()
        self._calls = 0

    async def complete(self, *args, **kwargs):
        self._calls += 1
        if self._calls == 1:
            return InvocationResult(
                provider_id=self.name,
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "out.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            )
        if self._calls == 2:
            raise _SimulatedWorkerCrash("worker crash after tool side effect")
        if self._calls == 3:
            return InvocationResult(
                provider_id=self.name,
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-2",
                        name="artifact.write_text",
                        arguments={"path": "out.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            )
        return InvocationResult(
            provider_id=self.name,
            content='{"done": true}',
            stop_reason=StopReason.END_TURN,
        )


async def test_new_tool_call_after_crash_is_a_new_effect_request(tmp_path) -> None:
    """A newly emitted call after crash is not implicit request redelivery.

    Attempt 1 durably completes its request, then the worker crashes before the
    node completes. The next model call emits a new tool call with identical
    payload, so Control allocates a distinct request and executes it again.
    """

    counter = [0]
    tools = _write_tool_registry(tmp_path, counter)
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service, gate_fn=_no_gate_fn())
    agent = OrchestratorAgent(
        provider=_CrashAfterFirstToolProvider(),
        control=control,
        workflow=_single_node_workflow(),
        tool_provider=tools,
        tool_runner=tools,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    # Admit the worker and execute its actual episode without the live host's
    # exception-cleanup path, modelling process death after the committed tool.
    # run_session now cleans up BaseException too, so throwing through that live
    # host would model an aborted attempt rather than a lost worker.
    from hydramind.control import ExecutionLeaseMode
    attempt = await control.open_node_execution(session.id, "work", harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.LEASED, trace_id="crashed-worker-trace")
    attempt = await control.grant_node_execution_lease(session.id, "work", attempt.id,
        owner="worker-dead", ttl_seconds=300)
    with pytest.raises(_SimulatedWorkerCrash):
        await agent._invoke_for_node(session=session, node_key="work", agent_role="writer", node_config={},
            execution_id=attempt.id, trace_id=attempt.trace_id, lease_token=attempt.lease_token)
    assert counter[0] == 1

    # The crashed attempt is still RUNNING with a lease; expire it so recovery
    # requeues the node on the next delivery (re-delivery path).
    crashed = await service.get_session(session.id)
    running = crashed.nodes["work"].attempts[-1]
    await service.heartbeat_execution_lease(
        session.id, running.id, lease_token=running.lease_token, ttl_seconds=1
    )
    later = datetime.now(UTC) + timedelta(seconds=5)
    original_now = session_service_module._now
    session_service_module._now = lambda: later
    try:
        second = await agent.run_session(
            session.id, execution_owner="worker-redelivery"
        )
    finally:
        session_service_module._now = original_now

    assert second.kind is RuntimeDecisionKind.COMPLETE
    assert counter[0] == 2
    refreshed = await service.get_session(session.id)
    assert refreshed.processed_idempotency_keys == {}
    requests = list(refreshed.effect_requests.values())
    assert len(requests) == 2
    assert requests[0].request_id != requests[1].request_id
    assert requests[0].intent_digest == requests[1].intent_digest
    assert requests[0].execution_id != requests[1].execution_id
    assert all(item.status is EffectRequestStatus.SUCCEEDED for item in requests)
    final_attempt = refreshed.nodes["work"].attempts[-1]
    assert len(final_attempt.tool_executions) == 1
    assert "reused_result" not in final_attempt.tool_executions[0].metadata


# --------------------------------------------------------------------------- #
# (b) memory writes — replayed prompt-affecting write is not double-appended
# --------------------------------------------------------------------------- #


def _agent_message_event() -> ObservationEvent:
    return ObservationEvent(
        kind=ObservationEventKind.AGENT_MESSAGE_SENT,
        session_id="sess-dup",
        node_key="collaborate",
        trace_id="trace-1",
        execution_id="exec-1",
        actor="writer",
        detail={
            "interaction_id": "interaction-exec-1",
            "turn_index": 0,
            "role": "writer",
            "content_preview": "draft-text",
        },
    )


async def test_agent_turn_memory_write_idempotent_under_replay() -> None:
    """Replaying the same AGENT_MESSAGE_SENT does not double-append the record."""

    store = InMemoryMemoryStore()
    authority = MemoryWriteAuthority(store)
    observer = AgentTurnMemoryObserver(authority)

    await observer.on_event(_agent_message_event())
    # Duplicate delivery replays the identical event.
    await observer.on_event(_agent_message_event())

    entries = await store.scan(MemoryScope.AGENT, "writer")
    assert len(entries) == 1
    assert entries[0].value["content_preview"] == "draft-text"


async def test_episode_memory_write_idempotent_under_replay() -> None:
    """Replaying the terminal event does not double-append the episode summary."""

    store = InMemoryMemoryStore()
    authority = MemoryWriteAuthority(store)

    def _new_observer() -> EpisodeProjectorObserver:
        return EpisodeProjectorObserver(authority, workflow_name="wf")

    started = ObservationEvent(
        kind=ObservationEventKind.NODE_EXECUTION_STARTED,
        session_id="sess-dup",
        node_key="work",
        trace_id="trace-1",
        execution_id="exec-1",
    )
    terminal = ObservationEvent(
        kind=ObservationEventKind.SESSION_COMPLETED,
        session_id="sess-dup",
        node_key="work",
        trace_id="trace-1",
        execution_id="exec-1",
    )

    obs1 = _new_observer()
    await obs1.on_event(started)
    await obs1.on_event(terminal)

    # A second worker delivery rebuilds + replays the same terminal projection.
    obs2 = _new_observer()
    await obs2.on_event(started)
    await obs2.on_event(terminal)

    entries = await store.scan(
        MemoryScope.WORKFLOW, "wf", key_prefix="episode.sess-dup"
    )
    assert len(entries) == 1


# --------------------------------------------------------------------------- #
# (c) repair counters — durable cap holds under duplicate delivery
# --------------------------------------------------------------------------- #


async def test_repair_counter_not_double_counted_under_duplicate_reserve() -> None:
    """The durable decision budget caps total reservations across re-deliveries."""

    service = SessionService(
        InMemorySessionStore(), goal_workflow_admission=lambda _proposal: None
    )
    budgeted = await service.create_goal_session(
        GoalWorkflowProposal(goal={"objective": "budget"}, blueprint=_single_node_workflow()),
        orchestration=SessionOrchestration.AUTONOMOUS,
        effective_execution_profile=goal_execution_profile().model_copy(
            update={"max_decision_rounds": 2}
        ),
    )
    await service.mark_session_running(budgeted.id)

    # First reservation succeeds (round 1 was the initial plan).
    assert (await service.reserve_decision_round(budgeted.id)).decision_rounds_used == 2
    # A duplicate delivery that replays the reservation cannot exceed the cap;
    # exhaustion fails the session instead of granting another round.
    replayed = await service.reserve_decision_round(budgeted.id)

    assert replayed.decision_rounds_used == 2
    assert replayed.status is SessionStatus.FAILED


# --------------------------------------------------------------------------- #
# (d) interaction turns — replayed interaction event is not double-appended
# --------------------------------------------------------------------------- #


async def test_interaction_turn_idempotent_under_duplicate_delivery() -> None:
    """Replaying the same interaction event does not double-append the turn."""

    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_single_node_workflow(), orchestration=SessionOrchestration.DECLARED)

    def _record(record_id: str) -> InteractionLogRecord:
        # Distinct random ``id`` per call, but identical LOGICAL identity, to
        # prove dedupe keys off logical identity (not the random id).
        return InteractionLogRecord(
            id=record_id,
            session_id=session.id,
            node_key="work",
            execution_id="exec-1",
            interaction_id="interaction-1",
            team_id="team-1",
            event_kind=InteractionLogEventKind.TURN_COMPLETED,
            actor="writer",
            turn_index=0,
            content_preview="turn output",
        )

    await service.record_interaction_event(session.id, _record("interaction-log-a"))
    # Duplicate delivery replays the same logical turn (different random id).
    await service.record_interaction_event(session.id, _record("interaction-log-b"))

    refreshed = await service.get_session(session.id)
    entries = refreshed.metadata["interaction_log"]["entries"]
    assert len(entries) == 1
    # A genuinely different turn IS appended (dedupe is not over-broad).
    other = InteractionLogRecord(
        session_id=session.id,
        node_key="work",
        execution_id="exec-1",
        interaction_id="interaction-1",
        team_id="team-1",
        event_kind=InteractionLogEventKind.TURN_COMPLETED,
        actor="reviewer",
        turn_index=1,
        content_preview="next turn",
    )
    await service.record_interaction_event(session.id, other)
    refreshed = await service.get_session(session.id)
    assert len(refreshed.metadata["interaction_log"]["entries"]) == 2


async def test_worker_duplicate_delivery_with_listobserver_records_once(
    tmp_path,
) -> None:
    """Two worker deliveries of one session produce a single completed-node run.

    Integration-level check combining the worker host, control ledger, and the
    observability emitter: the second delivery is a no-op (session terminal), so
    tool side effects, node attempts, and lease grants are not duplicated.
    """

    counter = [0]
    tools = _write_tool_registry(tmp_path, counter)
    observer = ListObserver()
    service = SessionService(InMemorySessionStore(), emitter=Emitter([observer]))
    agent = OrchestratorAgent(
        provider=MockProvider(
            scripted=[_write_turn(), ScriptedTurn(content='{"done": true}')]
        ),
        control=ControlPlane(service, gate_fn=_no_gate_fn()),
        workflow=_single_node_workflow(),
        tool_provider=tools,
        tool_runner=tools,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter()
    await queue.enqueue(session.id)
    await queue.enqueue(session.id)

    host = QueueExecutionHost(
        queue=queue, orchestrator=agent, worker_id="w1", lease_ttl_seconds=60
    )
    await host.run_once()
    await host.run_once()

    assert counter[0] == 1
    lease_grants = [
        e
        for e in observer.events
        if e.kind is ObservationEventKind.EXECUTION_LEASE_GRANTED
    ]
    assert len(lease_grants) == 1
    assert await queue.pending() == 0
    assert await queue.in_flight() == 0
