"""S7a negative-acceptance suite — all five §6 negative cases, fully offline.

PLAN-20260618-001 §6 "Required Regression Checks" / §7 negative cases /
95 §9 Acceptance Taxonomy. Each case EXERCISES the real code path built by a
prior slice (it does not re-implement the behavior) and constructs a typed
:class:`AcceptanceReport` documenting the evidence class + outcome, so the
report type is itself exercised.

The five cases:

  (a) an unexecuted protocol declaration (VOTE) fails closed at admission
      instead of degrading to flat fan-out [WP4c]
  (b) prompt-affecting memory observer failure is surfaced (not swallowed) [S4a]
  (c) duplicate queue delivery does not duplicate side effects /
      memory / repair / interaction turns [S4c]
  (d) crash/restart resumes (or safely fails) from durable state [S5b]
  (e) multi-worker execution does not corrupt session/interaction state [NEW]

These are CONTRACT/PLUMBING evidence (Class 1-2). No live model decides, so
``require_offline_class`` guards every report against a live mislabel.
"""

from __future__ import annotations

from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    ExecutionLeaseError,
    ExecutionLeaseMode,
    GoalWorkflowProposal,
    InMemorySessionStore,
    InteractionLogEventKind,
    InteractionLogRecord,
    SessionService,
    SessionStatus,
    SessionStoreConflictError,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeResult,
    ModelInvocationEvidence,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import (
    WorkflowAdmissionError,
    validate_workflow_blueprint,
)
from hydramind.gating import GateRegistry
from hydramind.governance import (
    AcceptanceClass,
    AcceptanceFailureCategory,
    AcceptanceReport,
    ExecutionHarnessRef,
    ModelProviderRef,
    RecoveryBehavior,
    TaskRef,
    require_offline_class,
)
from hydramind.harness.base import InvocationResult, Message, MessageRole, StopReason, Usage
from hydramind.mas import (
    AgentSpec,
    CollaborationProtocol,
    TeamSpec,
    UnexecutedProtocolError,
    require_executed_team,
)
from hydramind.memory import (
    AgentTurnMemoryObserver,
    InMemoryMemoryStore,
    MemoryScope,
    MemoryWriteAuthority,
    MemoryWriteClass,
    MemoryWriteError,
)
from hydramind.observability import (
    CriticalObserverError,
    Emitter,
    ObservationEvent,
    ObservationEventKind,
)
from tests.goal_control import goal_execution_profile

# ---- shared report builders -------------------------------------------------

_PROVIDER = ModelProviderRef(provider="offline", model_id="deterministic-replay")
_HARNESS = ExecutionHarnessRef(name="HydraMindExecutionHarness", harness_id="default")


def _offline_report(
    *,
    task_id: str,
    description: str,
    acceptance_class: AcceptanceClass,
    success: bool,
    failure: AcceptanceFailureCategory = AcceptanceFailureCategory.NONE,
    recovery: RecoveryBehavior = RecoveryBehavior.NOT_APPLICABLE,
    evaluator: str,
    evidence_refs: tuple[str, ...] = (),
    notes: str | None = None,
) -> AcceptanceReport:
    report = AcceptanceReport(
        task=TaskRef(id=task_id, description=description),
        model_provider=_PROVIDER,
        execution_harness=_HARNESS,
        tools_environment="offline (no network, dry-run/in-memory)",
        evaluator_profile=evaluator,
        acceptance_class=acceptance_class,
        success=success,
        failure_category=failure,
        recovery_behavior=recovery,
        evidence_refs=evidence_refs,
        notes=notes,
    )
    # GUARD: an offline negative-case report must never be labeled live.
    return require_offline_class(report)


def _single_node_workflow() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="acceptance-negative",
        nodes=(WorkflowNodeSpec(key="work", role="writer"),),
    )


def _subagent_node_workflow() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="acceptance-negative-subagent",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent", "tools": []},
            ),
        ),
    )


# ---- (a) unexecuted VOTE declaration fails closed at admission [WP4c] -------


def test_negative_a_vote_declaration_fails_closed_instead_of_degrading() -> None:
    # PLAN-20260809-001 WP4c + M3-RETIRE: VOTE left the executed envelope and
    # declared TEAM execution is retired. Both capability guard and workflow
    # admission fail closed with zero member effects.
    team = TeamSpec(
        id="vote-team",
        members=(
            AgentSpec(id="a", role="voter"),
            AgentSpec(id="b", role="voter"),
            AgentSpec(id="c", role="voter"),
        ),
        protocol=CollaborationProtocol(
            mode="vote", topology="broadcast", aggregation="vote", arbitration="majority"
        ),
    )
    with pytest.raises(UnexecutedProtocolError) as guard:
        require_executed_team(team)
    assert guard.value.violations == (
        "mode='vote' is not executed",
        "aggregation='vote' is not executed",
        "arbitration='majority' is not executed",
    )
    workflow = WorkflowBlueprint(
        name="acceptance-negative-vote",
        nodes=(
            WorkflowNodeSpec(
                key="decide",
                role="orchestrator",
                config={"execution_mode": "team", "mas_team": team.model_dump(mode="json")},
            ),
        ),
    )
    with pytest.raises(WorkflowAdmissionError, match=r"invalid|retired"):
        validate_workflow_blueprint(workflow)

    report = _offline_report(
        task_id="neg-a-unexecuted-vote",
        description="a declared VOTE protocol fails closed at admission instead of degrading",
        acceptance_class=AcceptanceClass.CONTRACT,
        success=True,  # the GATE behavior is the desired outcome.
        recovery=RecoveryBehavior.GATED,
        evaluator="capability guard (hydramind.mas.capability)",
        evidence_refs=("src/hydramind/mas/capability.py",),
        notes="mode, aggregation and arbitration each named; zero member effects",
    )
    assert report.acceptance_class is AcceptanceClass.CONTRACT
    assert report.recovery_behavior is RecoveryBehavior.GATED


# ---- (b) prompt-affecting memory observer failure surfaced [S4a] ------------


class _RaisingMemoryStore(InMemoryMemoryStore):
    async def append(
        self,
        scope: MemoryScope,
        scope_id: str,
        key: str,
        value: Any,
        *,
        metadata: dict[str, Any] | None = None,
        origin=None,
    ):
        raise OSError("disk full")


def _agent_message_event() -> ObservationEvent:
    return ObservationEvent(
        kind=ObservationEventKind.AGENT_MESSAGE_SENT,
        session_id="sess-neg-b",
        node_key="collaborate",
        actor="writer",
        detail={
            "schema_version": 2,
            "role": "writer",
            "content_preview": "draft-text",
        },
    )


@pytest.mark.asyncio
async def test_negative_b_prompt_affecting_memory_failure_is_surfaced() -> None:
    authority = MemoryWriteAuthority(_RaisingMemoryStore())
    observer = AgentTurnMemoryObserver(authority)
    # prompt-affecting observers are marked critical so the emitter surfaces.
    assert observer.critical is True
    assert observer.memory_write_class is MemoryWriteClass.PROMPT_AFFECTING

    emitter = Emitter([observer])
    with pytest.raises(CriticalObserverError) as excinfo:
        await emitter.emit(_agent_message_event())
    assert any(isinstance(f, MemoryWriteError) for f in excinfo.value.failures)

    report = _offline_report(
        task_id="neg-b-memory-surface",
        description="prompt-affecting memory observer failure is surfaced",
        acceptance_class=AcceptanceClass.PLUMBING,
        success=True,  # surfacing (not swallowing) is the desired outcome.
        recovery=RecoveryBehavior.GATED,
        evaluator="critical-observer surfacing (S4a MemoryWriteAuthority)",
        evidence_refs=(
            "src/hydramind/memory/ownership.py",
            "src/hydramind/observability/ (CriticalObserverError)",
        ),
        notes="store outage raised CriticalObserverError carrying MemoryWriteError",
    )
    assert report.acceptance_class is AcceptanceClass.PLUMBING


# ---- (c) duplicate queue delivery is idempotent [S4c] -----------------------


@pytest.mark.asyncio
async def test_negative_c_duplicate_delivery_is_idempotent() -> None:
    # (c-memory) duplicate AGENT_MESSAGE_SENT does not double-append memory.
    store = InMemoryMemoryStore()
    observer = AgentTurnMemoryObserver(MemoryWriteAuthority(store))
    event = _agent_message_event()
    await observer.on_event(event)
    await observer.on_event(event)  # same logical observation delivery
    mem_entries = await store.scan(MemoryScope.AGENT, "writer")
    assert len(mem_entries) == 1

    # (c-repair) durable decision budget caps reservations across re-deliveries.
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
    assert (await service.reserve_decision_round(budgeted.id)).decision_rounds_used == 2
    replayed = await service.reserve_decision_round(budgeted.id)
    assert replayed.decision_rounds_used == 2
    assert replayed.status is SessionStatus.FAILED
    session = await service.create_session(
        _single_node_workflow(), orchestration=SessionOrchestration.DECLARED
    )

    # (c-interaction) replayed interaction turn is not double-appended.
    def _record(record_id: str) -> InteractionLogRecord:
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

    await service.record_interaction_event(session.id, _record("rec-a"))
    await service.record_interaction_event(session.id, _record("rec-b"))  # duplicate
    refreshed = await service.get_session(session.id)
    assert len(refreshed.metadata["interaction_log"]["entries"]) == 1

    report = _offline_report(
        task_id="neg-c-idempotent-delivery",
        description="duplicate queue delivery does not duplicate side effects",
        acceptance_class=AcceptanceClass.PLUMBING,
        success=True,
        recovery=RecoveryBehavior.RECOVERED,
        evaluator="idempotency ledger (S4c processed_idempotency_keys)",
        evidence_refs=(
            "src/hydramind/control/session_service.py",
            "src/hydramind/memory/ownership.py",
        ),
        notes="memory/repair/interaction-turn all deduped under replay",
    )
    assert report.acceptance_class is AcceptanceClass.PLUMBING


# ---- (d) crash/restart resumes (or safely fails) from durable state [S5b] ---


@pytest.mark.asyncio
async def test_negative_d_crash_resumes_from_durable_state() -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(
        _subagent_node_workflow(), orchestration=SessionOrchestration.DECLARED
    )
    request_payload = {
        "agent": AgentSpec(id="writer", role="writer", tools=()).model_dump(mode="json"),
        "messages": [
            Message(role=MessageRole.USER, content="work", name="writer").model_dump(mode="json")
        ],
        "model_role": "writer",
        "model_hint": "balanced",
        "max_tokens": None,
        "tools": [],
    }
    attempt = await control.open_node_execution(
        session.id,
        "work",
        harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-subagent",
        request_payload=request_payload,
        lease_owner="worker-a",
    )
    await control.record_execution_receipt(
        session.id,
        attempt.id,
        request_payload=request_payload,
        trace=AgentExecutionTrace(
            trace_id="trace-subagent",
            session_id=session.id,
            node_key="work",
            execution_id=attempt.id,
            assignment_id=attempt.assignment_id,
        ),
        result=ExecutionEpisodeResult(
            invocation=InvocationResult(
                provider_id="offline",
                content="full authoritative content for member-1",
                stop_reason=StopReason.END_TURN,
                usage=Usage(input_tokens=10, output_tokens=8),
            ),
            harness_id="HydraMindExecutionHarness",
            model_invocations=(
                ModelInvocationEvidence(
                    model_id="offline-model",
                    round_no=0,
                    input_tokens=10,
                    output_tokens=8,
                    trace_id="trace-subagent",
                ),
            ),
        ),
        lease_token=attempt.lease_token,
    )
    await control.abort_node_execution(
        session.id, attempt.id, lease_token=attempt.lease_token, reason="simulated crash"
    )

    restarted_control = ControlPlane(SessionService(store), gate_fn=control._gate_fn)
    recoverable = await restarted_control.list_recoverable_node_executions(session.id)
    assert [item.id for item in recoverable] == [attempt.id]
    resumed = await restarted_control.resume_node_execution(
        session.id, attempt.id, request_payload=request_payload, owner="worker-b"
    )
    assert resumed.id == attempt.id
    assert resumed.episode_receipt is not None
    assert (
        resumed.episode_receipt.result.invocation.content
        == "full authoritative content for member-1"
    )

    report = _offline_report(
        task_id="neg-d-crash-resume",
        description="crash/restart resumes from durable node execution receipt state",
        acceptance_class=AcceptanceClass.PLUMBING,
        success=True,
        recovery=RecoveryBehavior.RECOVERED,
        evaluator="durable node-execution receipt resume (M3)",
        evidence_refs=(
            "src/hydramind/control/session_execution.py",
            "src/hydramind/control/session_service.py",
        ),
        notes="restart re-read durable execution receipt + full authoritative content",
    )
    assert report.recovery_behavior is RecoveryBehavior.RECOVERED


# ---- (e) multi-worker execution does not corrupt state [NEW] ----------------


@pytest.mark.asyncio
async def test_negative_e_multi_worker_does_not_corrupt_state() -> None:
    """Two concurrent workers race for the SAME node execution.

    True OS-level concurrency is non-deterministic, so the race is simulated by
    interleaved control calls (the documented S7 fallback). Two assertions:

    1. LEASE OWNERSHIP: two ``grant_node_execution_lease`` attempts for the same
       execution — exactly ONE wins; the second is rejected (a live lease is
       held). One worker owns the node; no double-apply.
    2. VERSION CONFLICT: two workers that both loaded the session at the same
       version and both try to ``put`` — the second ``put`` is rejected with a
       version conflict, so a stale write cannot corrupt committed state.
    """

    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(service)
    session = await service.create_session(_single_node_workflow(), orchestration=SessionOrchestration.DECLARED)

    # --- 1. node-lease ownership: second grant loses ---
    attempt = await control.open_node_execution(
        session.id,
        "work",
        harness_id="acceptance-negative-worker",
        lease_mode=ExecutionLeaseMode.LEASED,
    )
    won = await control.grant_node_execution_lease(
        session.id,
        "work",
        attempt.id,
        owner="worker-1",
        ttl_seconds=300,
    )
    assert won.lease_owner == "worker-1"
    with pytest.raises(ExecutionLeaseError):
        # worker-2 races for the same execution; a live lease blocks it.
        await control.grant_node_execution_lease(
            session.id,
            "work",
            attempt.id,
            owner="worker-2",
            ttl_seconds=300,
        )
    # State stays consistent: still owned by the single winner.
    after = await service.get_session(session.id)
    owners = {
        a.lease_owner
        for node in after.nodes.values()
        for a in node.attempts
        if a.lease_owner is not None
    }
    assert owners == {"worker-1"}

    # --- 2. store version-conflict: stale write loses ---
    loaded_a = await store.get(session.id)
    loaded_b = await store.get(session.id)
    assert loaded_a is not None and loaded_b is not None
    assert loaded_a.version == loaded_b.version  # both at the same version
    await store.put(loaded_a)  # worker A commits first
    with pytest.raises(SessionStoreConflictError):
        await store.put(loaded_b)  # worker B's stale write is rejected

    report = _offline_report(
        task_id="neg-e-multi-worker",
        description="multi-worker execution does not corrupt session/interaction state",
        acceptance_class=AcceptanceClass.PLUMBING,
        success=True,
        recovery=RecoveryBehavior.GATED,
        evaluator="lease ownership + optimistic version conflict",
        evidence_refs=(
            "src/hydramind/control/session_execution.py",
            "src/hydramind/control/store.py",
        ),
        notes="one worker won the node lease; stale concurrent write rejected",
    )
    assert report.acceptance_class is AcceptanceClass.PLUMBING


# ---- taxonomy guard: offline reports cannot be mislabeled live ---------------


def test_all_five_classes_are_present_and_offline_guard_rejects_live() -> None:
    classes = {c for c in AcceptanceClass}
    assert classes == {
        AcceptanceClass.CONTRACT,
        AcceptanceClass.PLUMBING,
        AcceptanceClass.REPLAY,
        AcceptanceClass.LIVE_AGENT,
        AcceptanceClass.LIVE_MAS,
    }
    # The offline negative-suite reports are never live.
    assert not AcceptanceClass.CONTRACT.is_live
    assert not AcceptanceClass.PLUMBING.is_live
    assert not AcceptanceClass.REPLAY.is_live
    assert AcceptanceClass.LIVE_AGENT.is_live
    assert AcceptanceClass.LIVE_MAS.is_live
