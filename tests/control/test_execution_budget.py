"""WP5 admitted execution-budget (max_steps / max_tool_rounds) tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from hydramind.cli import main as cli_main
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    EffectiveExecutionProfile,
    ExecutionBudgetExhaustedError,
    ExecutionLeaseMode,
    InMemorySessionStore,
    InvalidTransitionError,
    NodeStatus,
    RuntimeDecisionKind,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeResult,
    ModelInvocationEvidence,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import GateRegistry
from hydramind.harness import InvocationResult, Message, MessageRole, StopReason, ToolCall, Usage
from hydramind.mas import AgentSpec
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    OrchestratorAgent,
    PromptLibrary,
)
from hydramind.runtime import (
    build_runtime_bundle,
    create_queued_goal_session,
    create_queued_session,
    load_workflow_blueprint,
    run_queued_goal_session_once,
    run_queued_session_once,
    run_workflow_file,
)
from hydramind.runtime_worker import WorkerDeliveryAction
from hydramind.testing import MockProvider, ScriptedTurn


def _no_gate_control(
    store: InMemorySessionStore | SqliteSessionStore,
    *,
    emitter: Emitter | None = None,
) -> tuple[SessionService, ControlPlane]:
    service = SessionService(store, emitter=emitter)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        ).to_gate_fn(),
    )
    return service, control


def _linear_blueprint(
    count: int,
    *,
    subagent: bool = False,
    max_steps: int | None = None,
    max_tool_rounds: int | None = None,
) -> WorkflowBlueprint:
    nodes: list[WorkflowNodeSpec] = []
    for idx in range(count):
        key = f"step_{idx + 1}"
        requires = (f"step_{idx}",) if idx > 0 else ()
        config = (
            {
                "execution_mode": "subagent",
                "mas_agent": {"id": key, "role": "executor", "tools": []},
                "tools": [],
            }
            if subagent
            else {}
        )
        nodes.append(
            WorkflowNodeSpec(
                key=key,
                role="executor",
                requires=requires,
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=config,
            )
        )
    return WorkflowBlueprint(
        name=f"linear-{count}",
        nodes=tuple(nodes),
        max_steps=max_steps,
        max_tool_rounds=max_tool_rounds,
    )


def _profile(
    *,
    max_steps: int | None = None,
    max_tool_rounds: int | None = None,
) -> EffectiveExecutionProfile:
    return EffectiveExecutionProfile(
        external_prompt_identity=PromptLibrary().canonical_identity(),
        max_steps=max_steps,
        max_tool_rounds=max_tool_rounds,
    )


def test_profile_and_blueprint_budget_validation_and_digests(tmp_path: Path) -> None:
    p1 = _profile(max_steps=3, max_tool_rounds=4)
    p2 = _profile(max_steps=5, max_tool_rounds=4)
    assert p1.canonical_identity != p2.canonical_identity

    with pytest.raises(ValidationError):
        _profile(max_steps=0)
    with pytest.raises(ValidationError):
        EffectiveExecutionProfile(
            external_prompt_identity=PromptLibrary().canonical_identity(),
            max_steps=True,  # type: ignore[arg-type]
        )

    b1 = _linear_blueprint(2, max_steps=3, max_tool_rounds=4)
    b2 = _linear_blueprint(2, max_steps=4, max_tool_rounds=4)
    assert workflow_blueprint_digest(b1) != workflow_blueprint_digest(b2)

    valid_yaml = tmp_path / "valid.yaml"
    valid_yaml.write_text(
        "name: budget-flow\nmax_steps: 4\nmax_tool_rounds: 6\nnodes:\n"
        "  - key: a\n    role: executor\n",
        encoding="utf-8",
    )
    loaded = load_workflow_blueprint(valid_yaml)
    assert loaded.max_steps == 4
    assert loaded.max_tool_rounds == 6

    bad_bool = tmp_path / "bad_bool.yaml"
    bad_bool.write_text(
        "name: bad\nmax_steps: true\nnodes:\n  - key: a\n    role: executor\n",
        encoding="utf-8",
    )
    with pytest.raises(TypeError, match="max_steps must be an integer"):
        load_workflow_blueprint(bad_bool)

    bad_zero = tmp_path / "bad_zero.yaml"
    bad_zero.write_text(
        "name: bad\nmax_tool_rounds: 0\nnodes:\n  - key: a\n    role: executor\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="max_tool_rounds must be >= 1"):
        load_workflow_blueprint(bad_zero)


@pytest.mark.asyncio
async def test_control_enforces_exact_max_steps_on_direct_and_subagent_dags() -> None:
    for subagent in (False, True):
        store = InMemorySessionStore()
        observer = ListObserver()
        service, control = _no_gate_control(store, emitter=Emitter([observer]))
        bp_exact = _linear_blueprint(2, subagent=subagent, max_steps=2)
        agent_ok = OrchestratorAgent(
            provider=MockProvider(
                scripted=[ScriptedTurn(content="ok-1"), ScriptedTurn(content="ok-2")]
            ),
            control=control,
            workflow=bp_exact,
            effective_execution_profile=_profile(max_steps=2),
        )
        sess_ok = await agent_ok.start_session(orchestration=SessionOrchestration.DECLARED)
        decision_ok = await agent_ok.run_session(sess_ok.id)
        final_ok = await service.get_session(sess_ok.id)
        assert decision_ok.kind is RuntimeDecisionKind.COMPLETE
        assert final_ok.status is SessionStatus.COMPLETED
        assert final_ok.execution_steps_used == 2
        assert final_ok.execution_steps_remaining == 0

        # 3-node DAG with max_steps=2 must fail durably inside Control before node 3 runs.
        observer_fail = ListObserver()
        service_f, control_f = _no_gate_control(
            InMemorySessionStore(), emitter=Emitter([observer_fail])
        )
        bp_over = _linear_blueprint(3, subagent=subagent, max_steps=2)
        provider_over = MockProvider(
            scripted=[
                ScriptedTurn(content="ok-1"),
                ScriptedTurn(content="ok-2"),
                ScriptedTurn(content="should-never-run"),
            ]
        )
        agent_over = OrchestratorAgent(
            provider=provider_over,
            control=control_f,
            workflow=bp_over,
            effective_execution_profile=_profile(max_steps=2),
        )
        sess_over = await agent_over.start_session(orchestration=SessionOrchestration.DECLARED)
        decision_over = await agent_over.run_session(sess_over.id)
        final_over = await service_f.get_session(sess_over.id)

        assert decision_over.kind is RuntimeDecisionKind.FAIL
        assert final_over.status is SessionStatus.FAILED
        assert final_over.error_message == "execution step budget exhausted: 2 of 2 steps used"
        assert final_over.execution_steps_used == 2
        assert final_over.nodes["step_3"].status is NodeStatus.QUEUED
        assert len(final_over.nodes["step_3"].attempts) == 0
        assert len(provider_over.invocations) == 2
        assert any(
            event.kind is ObservationEventKind.SESSION_FAILED
            for event in observer_fail.events
        )


@pytest.mark.asyncio
async def test_control_step_budget_persists_across_sqlite_restart_without_reset(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "budget-restart.sqlite"
    bp = _linear_blueprint(3, max_steps=2)
    profile = _profile(max_steps=2)

    # Process 1 executes step_1 (1 of 2 steps used), then crashes/exits on step_2.
    store1 = SqliteSessionStore(db_path)
    _, control1 = _no_gate_control(store1)
    agent1 = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content="step-1")]),
        control=control1,
        workflow=bp,
        effective_execution_profile=profile,
    )
    session = await agent1.start_session(orchestration=SessionOrchestration.DECLARED)
    # Run step_1 only by opening + completing via a single-step max or direct start_attempt:
    # Simulate Process 1 opening & committing step_1 cleanly, then terminating.
    attempt1 = await control1.open_node_execution(
        session.id, "step_1", harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
    )
    await control1.service.abort_node_execution(
        session.id,
        attempt1.id,
        lease_token=None,
        reason="simulated crash before step 1 commit",
    )
    reloaded_mid = await SqliteSessionStore(db_path).get(session.id)
    assert reloaded_mid is not None
    assert reloaded_mid.execution_steps_used == 1

    # Process 2 resumes from SQLite with a fresh OrchestratorAgent:
    # step_1 retry consumes step 2 of 2; step_2 must hit Control's durable budget!
    store2 = SqliteSessionStore(db_path)
    service2, control2 = _no_gate_control(store2)
    provider2 = MockProvider(
        scripted=[ScriptedTurn(content="step-1-retried"), ScriptedTurn(content="never")]
    )
    agent2 = OrchestratorAgent(
        provider=provider2,
        control=control2,
        workflow=bp,
        effective_execution_profile=profile,
    )
    decision = await agent2.run_session(session.id)
    final = await service2.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.FAIL
    assert final.status is SessionStatus.FAILED
    assert final.execution_steps_used == 2
    assert final.nodes["step_1"].status is NodeStatus.COMPLETED
    assert final.nodes["step_2"].status is NodeStatus.QUEUED
    assert len(provider2.invocations) == 1

    # Direct open_node_execution on a fresh RUNNING session at budget also fails closed.
    session_direct = await service2.create_session(
        bp,
        orchestration=SessionOrchestration.DECLARED,
        effective_execution_profile=_profile(max_steps=1),
    )
    a_direct = await control2.open_node_execution(
        session_direct.id, "step_1", harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
    )
    await service2.abort_node_execution(
        session_direct.id, a_direct.id, lease_token=None, reason="abort 1"
    )
    with pytest.raises(ExecutionBudgetExhaustedError, match="1 of 1"):
        await control2.open_node_execution(
            session_direct.id, "step_1", harness_id="HydraMindExecutionHarness",
            lease_mode=ExecutionLeaseMode.NO_LEASE,
        )
    failed_direct = await service2.get_session(session_direct.id)
    assert failed_direct.status is SessionStatus.FAILED


@pytest.mark.asyncio
async def test_receipt_post_processing_resume_does_not_consume_extra_step() -> None:
    store = InMemorySessionStore()
    service, control = _no_gate_control(store)
    bp = _linear_blueprint(1, subagent=True, max_steps=1)
    profile = _profile(max_steps=1)
    session = await service.create_session(
        bp,
        orchestration=SessionOrchestration.DECLARED,
        effective_execution_profile=profile,
    )
    request_payload = {
        "agent": AgentSpec(id="step_1", role="executor", tools=()).model_dump(mode="json"),
        "messages": [
            Message(role=MessageRole.USER, content="hi", name="step_1").model_dump(mode="json")
        ],
        "model_role": "executor",
        "model_hint": "balanced",
        "max_tokens": None,
        "tools": [],
    }
    attempt = await control.open_node_execution(
        session.id,
        "step_1",
        harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-1",
        request_payload=request_payload,
        lease_owner="worker-1",
        lease_ttl_seconds=1,
    )
    assert attempt.lease_token is not None
    await control.record_execution_receipt(
        session.id,
        attempt.id,
        request_payload=request_payload,
        trace=AgentExecutionTrace(
            session_id=session.id,
            node_key="step_1",
            execution_id=attempt.id,
            trace_id="trace-1",
            assignment_id=attempt.assignment_id,
        ),
        result=ExecutionEpisodeResult(
            invocation=InvocationResult(
                provider_id="mock",
                content="done",
                stop_reason=StopReason.END_TURN,
                usage=Usage(input_tokens=3, output_tokens=2),
                model_id="mock",
            ),
            harness_id="HydraMindExecutionHarness",
            model_invocations=(
                ModelInvocationEvidence(
                    model_id="mock",
                    round_no=0,
                    input_tokens=3,
                    output_tokens=2,
                    trace_id="trace-1",
                ),
            ),
        ),
        lease_token=attempt.lease_token,
    )
    # Expire worker-1's lease so worker-2 can resume receipt post-processing.
    stored_before = await store.get(session.id)
    assert stored_before is not None
    stored_attempt = stored_before.nodes["step_1"].latest_attempt()
    assert stored_attempt is not None
    stored_attempt.lease_expires_at = datetime(2000, 1, 1, tzinfo=UTC)
    await store.put(stored_before)

    # Budget is already 1/1; resuming this SAME receipt-bearing attempt must succeed.
    resumed = await control.resume_node_execution(
        session.id,
        attempt.id,
        request_payload=request_payload,
        owner="worker-2",
        ttl_seconds=60,
    )
    assert resumed.id == attempt.id
    stored = await service.get_session(session.id)
    assert stored.execution_steps_used == 1
    assert stored.status is SessionStatus.RUNNING


@pytest.mark.asyncio
async def test_agent_and_goal_agent_reject_conflicting_budget_vs_profile() -> None:
    _, control = _no_gate_control(InMemorySessionStore())
    bp = _linear_blueprint(1)

    with pytest.raises(ValueError, match="max_steps"):
        OrchestratorAgent(
            provider=MockProvider(),
            control=control,
            workflow=bp,
            max_steps=5,
            effective_execution_profile=_profile(max_steps=2),
        )
    with pytest.raises(ValueError, match="max_tool_rounds"):
        OrchestratorAgent(
            provider=MockProvider(),
            control=control,
            workflow=bp,
            max_tool_rounds=8,
            effective_execution_profile=_profile(max_tool_rounds=3),
        )

    goal_profile = EffectiveExecutionProfile(
        external_prompt_identity=PromptLibrary().canonical_identity(),
        enable_episodic_memory=False,
        enable_agent_memory=False,
        max_tool_rounds=4,
        max_steps=2,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    with pytest.raises(ValueError, match="max_steps"):
        GoalDrivenOrchestratorAgent(
            provider=MockProvider(),
            control=control,
            max_tool_rounds=4,
            max_steps=9,
            effective_execution_profile=goal_profile,
        )


@pytest.mark.asyncio
async def test_goal_session_max_steps_enforced_and_bound_on_worker_resume(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "goal-budget.sqlite"
    plan_json = json.dumps(
        {
            "tasks": [
                {"key": "t1", "role": "executor", "execution_mode": "direct"},
                {"key": "t2", "role": "executor", "requires": ["t1"], "execution_mode": "direct"},
            ]
        }
    )
    session = await create_queued_goal_session(
        GoalSpec(objective="two steps with max_steps=1"),
        provider=MockProvider(scripted=[ScriptedTurn(content=plan_json)]),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        max_steps=1,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    assert session.effective_execution_profile is not None
    assert session.effective_execution_profile.max_steps == 1

    # Mismatched worker max_steps fails closed before any model call.
    mismatch_provider = MockProvider(scripted=[ScriptedTurn(content="never")])
    mismatch = await run_queued_goal_session_once(
        session_id=session.id,
        provider=mismatch_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        max_steps=5,
    )
    assert mismatch.status == "error"
    assert mismatch.error_type == "GoalExecutionBindingError"
    assert mismatch_provider.invocations == []

    # Worker omitting max_steps adopts admitted max_steps=1 -> runs t1, fails durably on t2.
    run_provider = MockProvider(
        scripted=[ScriptedTurn(content="t1-done"), ScriptedTurn(content="never")]
    )
    result = await run_queued_goal_session_once(
        session_id=session.id,
        provider=run_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
    )
    stored = await SqliteSessionStore(store_path).get(session.id)
    assert result.status == "failed"
    assert stored is not None
    assert stored.status is SessionStatus.FAILED
    assert stored.error_message == "execution step budget exhausted: 1 of 1 steps used"
    assert len(run_provider.invocations) == 1


@pytest.mark.asyncio
async def test_static_workflow_yaml_and_worker_budget_binding(tmp_path: Path) -> None:
    wf = tmp_path / "workflow.yaml"
    store_path = tmp_path / "static-budget.sqlite"
    policy = BUILTIN_NO_GATE_POLICY
    wf.write_text(
        f"""
name: yaml-budget
max_steps: 1
max_tool_rounds: 3
nodes:
  - key: a
    role: executor
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
  - key: b
    role: executor
    requires: [a]
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )
    bundle = build_runtime_bundle(wf, provider=MockProvider(), env_file=None)
    assert bundle.effective_execution_profile.max_steps == 1
    assert bundle.effective_execution_profile.max_tool_rounds == 3

    # CLI override beats YAML on run_workflow_file
    sess_ok = await run_workflow_file(
        wf,
        provider=MockProvider(
            scripted=[ScriptedTurn(content="a"), ScriptedTurn(content="b")]
        ),
        env_file=None,
        max_steps=2,
    )
    assert sess_ok.status is SessionStatus.COMPLETED
    assert sess_ok.effective_execution_profile is not None
    assert sess_ok.effective_execution_profile.max_steps == 2

    # Queued worker must match admitted budget; mismatch fails closed.
    queued = await create_queued_session(
        wf,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        max_steps=2,
    )
    bad_worker = await run_queued_session_once(
        wf,
        session_id=queued.id,
        provider=MockProvider(scripted=[ScriptedTurn(content="never")]),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        max_steps=5,
    )
    assert bad_worker.status == "error"
    assert bad_worker.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert bad_worker.error_type == "StaticExecutionBindingError"

    good_worker = await run_queued_session_once(
        wf,
        session_id=queued.id,
        provider=MockProvider(
            scripted=[ScriptedTurn(content="a"), ScriptedTurn(content="b")]
        ),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        max_steps=2,
    )
    assert good_worker.status == "completed"


def test_cli_run_supports_max_steps_and_trace_path_with_real_token_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wf = tmp_path / "workflow.yaml"
    trace_path = tmp_path / "run-trace.jsonl"
    policy = BUILTIN_NO_GATE_POLICY
    wf.write_text(
        f"""
name: cli-budget-trace
nodes:
  - key: a
    role: executor
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
  - key: b
    role: executor
    requires: [a]
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )
    rc = cli_main(
        [
            "run",
            str(wf),
            "--provider",
            "mock",
            "--max-steps",
            "1",
            "--max-tool-rounds",
            "2",
            "--trace-path",
            str(trace_path),
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "failed"
    assert "1 of 1 steps used" in out["error"]
    assert trace_path.exists()

    rc_trace = cli_main(["trace", str(trace_path), "--mode", "summary", "--json"])
    assert rc_trace == 0
    summaries = json.loads(capsys.readouterr().out)
    assert len(summaries) == 1
    assert summaries[0]["terminal_status"] == "session_failed"
    assert summaries[0]["model_invocation_count"] == 1


@pytest.mark.asyncio
async def test_duplicate_or_invalid_start_attempt_at_budget_does_not_fail_live_session() -> None:
    store = InMemorySessionStore()
    service, control = _no_gate_control(store)
    bp = _linear_blueprint(1, subagent=True, max_steps=1)
    session = await service.create_session(
        bp,
        orchestration=SessionOrchestration.DECLARED,
        effective_execution_profile=_profile(max_steps=1),
    )
    request_payload = {
        "agent": AgentSpec(id="step_1", role="executor", tools=()).model_dump(mode="json"),
        "messages": [
            Message(role=MessageRole.USER, content="hi", name="step_1").model_dump(mode="json")
        ],
        "model_role": "executor",
        "model_hint": "balanced",
        "max_tokens": None,
        "tools": [],
    }
    attempt = await control.open_node_execution(
        session.id,
        "step_1",
        harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-live",
        request_payload=request_payload,
        lease_owner="worker-1",
        lease_ttl_seconds=60,
    )
    assert attempt.lease_token is not None

    # Duplicate delivery on the same RUNNING node at 1/1 budget must reject without failing session.
    with pytest.raises(InvalidTransitionError, match="already has a running execution"):
        await control.open_node_execution(
            session.id,
            "step_1",
            harness_id="HydraMindExecutionHarness",
            lease_mode=ExecutionLeaseMode.LEASED,
            trace_id="trace-dup",
            request_payload=request_payload,
            lease_owner="worker-2",
            lease_ttl_seconds=60,
        )
    live = await service.get_session(session.id)
    assert live.status is SessionStatus.RUNNING
    live_attempt = live.nodes["step_1"].latest_attempt()
    assert live_attempt is not None
    assert live_attempt.lease_token == attempt.lease_token

    # Invalid missing payload at 1/1 budget also raises InvalidTransitionError without mutation.
    with pytest.raises(InvalidTransitionError, match="SUBAGENT admission requires"):
        await service.start_attempt(
            session.id,
            "step_1",
            harness_id="HydraMindExecutionHarness",
            lease_mode=ExecutionLeaseMode.NO_LEASE,
        )
    still_live = await service.get_session(session.id)
    assert still_live.status is SessionStatus.RUNNING


@pytest.mark.asyncio
async def test_completed_session_at_budget_is_never_failed_by_budget_check() -> None:
    store = InMemorySessionStore()
    service, control = _no_gate_control(store)
    bp = _linear_blueprint(1, max_steps=1)
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content="done")]),
        control=control,
        workflow=bp,
        effective_execution_profile=_profile(max_steps=1),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    completed = await service.get_session(session.id)
    assert completed.status is SessionStatus.COMPLETED

    await service.check_execution_step_budget(session.id, node_key="step_1")
    with pytest.raises(RuntimeError, match="cannot open execution"):
        await control.open_node_execution(
            session.id,
            "step_1",
            harness_id="HydraMindExecutionHarness",
            lease_mode=ExecutionLeaseMode.NO_LEASE,
        )
    still_completed = await service.get_session(session.id)
    assert still_completed.status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_orchestrator_rejects_explicit_budget_when_profile_is_unbounded() -> None:
    _, control = _no_gate_control(InMemorySessionStore())
    bp = _linear_blueprint(1)
    unbounded = _profile(max_steps=None, max_tool_rounds=None)

    with pytest.raises(ValueError, match="effective profile does not match max_steps"):
        OrchestratorAgent(
            provider=MockProvider(),
            control=control,
            workflow=bp,
            max_steps=5,
            effective_execution_profile=unbounded,
        )
    with pytest.raises(ValueError, match="effective profile does not match max_tool_rounds"):
        OrchestratorAgent(
            provider=MockProvider(),
            control=control,
            workflow=bp,
            max_tool_rounds=6,
            effective_execution_profile=unbounded,
        )
    with pytest.raises(ValueError, match="max_tool_rounds must be >= 0"):
        OrchestratorAgent(
            provider=MockProvider(),
            control=control,
            workflow=bp,
            max_tool_rounds=-1,
        )
    with pytest.raises(ValueError, match="max_steps must be an integer"):
        OrchestratorAgent(
            provider=MockProvider(),
            control=control,
            workflow=bp,
            max_steps=True,  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_autonomous_revision_preserves_prior_attempts_in_step_budget(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "goal-revise-budget.sqlite"
    plan_json = json.dumps(
        {
            "tasks": [
                {"key": "t1", "role": "executor", "execution_mode": "direct"},
            ]
        }
    )
    revise_add_t2 = json.dumps(
        {
            "add_tasks": [
                {"key": "t2", "role": "executor", "execution_mode": "direct"},
            ],
            "remove_task_keys": ["t1"],
            "rationale": "replace completed work with follow-up",
        }
    )
    # Round 1: initial plan (t1). Execution step 1: runs t1.
    # Round 2 (READY_SET_EMPTY): removes t1 (STALE) and adds t2 -> t1's attempt must still count!
    # With max_steps=1, opening t2 must exhaust Control's durable 1/1 step budget.
    provider = MockProvider(
        scripted=[
            ScriptedTurn(content=plan_json),
            ScriptedTurn(content="t1-output"),
            ScriptedTurn(content=revise_add_t2),
            ScriptedTurn(content="t2-should-never-run"),
        ]
    )
    session = await create_queued_goal_session(
        GoalSpec(objective="verify step budget across revisions"),
        provider=provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        max_steps=1,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    result = await run_queued_goal_session_once(
        session_id=session.id,
        provider=provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
    )
    stored = await SqliteSessionStore(store_path).get(session.id)
    assert result.status == "failed"
    assert stored is not None
    assert stored.status is SessionStatus.FAILED
    assert stored.execution_steps_used == 1
    assert stored.error_message == "execution step budget exhausted: 1 of 1 steps used"
    assert stored.nodes["t1"].status is NodeStatus.STALE
    assert stored.nodes["t2"].status is NodeStatus.QUEUED


@pytest.mark.asyncio
async def test_yaml_max_tool_rounds_actually_bounds_harness_tool_loop(
    tmp_path: Path,
) -> None:
    wf = tmp_path / "tool-budget.yaml"
    policy = BUILTIN_NO_GATE_POLICY
    wf.write_text(
        f"""
name: yaml-tool-budget
max_tool_rounds: 1
nodes:
  - key: work
    role: executor
    tools: [time.now]
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )
    tool_turn_1 = ScriptedTurn(
        content="",
        tool_calls=(ToolCall(id="c1", name="time.now", arguments={}),),
        stop_reason=StopReason.TOOL_USE,
    )
    tool_turn_2 = ScriptedTurn(
        content="",
        tool_calls=(ToolCall(id="c2", name="time.now", arguments={}),),
        stop_reason=StopReason.TOOL_USE,
    )
    # With max_tool_rounds=1, Harness runs 1 tool round + 1 final model call;
    # the second tool request hits the cap and never executes tool c2.
    provider = MockProvider(
        scripted=[tool_turn_1, tool_turn_2, ScriptedTurn(content="never")]
    )
    session = await run_workflow_file(
        wf,
        provider=provider,
        env_file=None,
        artifact_root=tmp_path / "artifacts",
    )
    attempt = session.nodes["work"].latest_attempt()
    assert attempt is not None
    assert len(attempt.tool_executions) == 1
    assert len(provider.invocations) == 2

