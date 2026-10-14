"""PLAN-20260809-003 WP0 executable RED for resumed execution binding.

The tests in this module drive the public queued-runtime API against SQLite.
Known production defects are marked xfail only after the forbidden trajectory
has been observed.  Running with ``--runxfail`` therefore exposes the desired
contract as ordinary failing assertions instead of turning RED evidence green.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import hydramind.runtime as runtime_module
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    HumanDecision,
    NodeResolution,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    RuntimeSession,
    SqliteSessionStore,
)
from hydramind.gating import GateContract, GateRegistry
from hydramind.orchestration import (
    GoalSpec,
    PlanDelta,
    PlanTaskSpec,
    StaticExecutionBindingError,
)
from hydramind.orchestration.goal_session_state import GoalSessionState
from hydramind.queue import InMemoryQueueAdapter
from hydramind.runtime import (
    build_goal_runtime_bundle,
    build_runtime_bundle,
    create_queued_goal_session,
    create_queued_session,
    run_queued_goal_session_once,
    run_queued_session_once,
)
from hydramind.runtime_worker import (
    QueueExecutionHost,
    WorkerDeliveryAction,
    WorkerRunResult,
)
from hydramind.testing import MockProvider, ScriptedTurn
from tests.gate_facts import FixedFactEvaluator


def _write_static_workflow(
    path: Path,
    *,
    role: str,
    config_marker: str,
) -> None:
    policy = BUILTIN_NO_GATE_POLICY
    path.write_text(
        f"""
name: wp0_static_binding
nodes:
  - key: work
    role: {role}
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
    config:
      wp0_marker: {config_marker}
""",
        encoding="utf-8",
    )


def _write_prompts(path: Path, **systems: str) -> None:
    entries = []
    for role, system in systems.items():
        entries.append(
            f"""{role}:
  system: {system}
  user_template: "node={{node_key}} input={{input}}"
"""
        )
    path.write_text("\n".join(entries), encoding="utf-8")


def _plan_turn(*, role: str = "writer") -> ScriptedTurn:
    return ScriptedTurn(
        content=f'{{"tasks": [{{"key": "work", "role": "{role}", "execution_mode": "direct"}}]}}'
    )


def _write_two_node_gate_workflow(
    path: Path,
    *,
    second_role: str,
    gate_registry: GateRegistry,
) -> None:
    gate_profile = gate_registry.profile
    no_gate = BUILTIN_NO_GATE_POLICY
    path.write_text(
        f"""
name: wp0_cross_worker
nodes:
  - key: review
    role: reviewer
    gate_policy:
      mode: required
      profile_ref: {gate_profile.ref}
      profile_version: "{gate_profile.version}"
      profile_digest: {gate_profile.digest}
  - key: finish
    role: {second_role}
    requires: [review]
    gate_policy:
      mode: {no_gate.mode.value}
      profile_ref: {no_gate.profile_ref}
      profile_version: "{no_gate.profile_version}"
      profile_digest: {no_gate.profile_digest}
""",
        encoding="utf-8",
    )


def _write_gate_registry(path: Path, *, profile_ref: str, contract_ref: str) -> None:
    path.write_text(
        f'''from hydramind.gating import GateContract, GateRegistry
from tests.gate_facts import FixedFactEvaluator


def build_gate_registry():
    return GateRegistry(
        [FixedFactEvaluator(GateContract(
            ref="{contract_ref}",
            applies_to_nodes=("review",),
        ))],
        profile_ref="{profile_ref}",
    )
''',
        encoding="utf-8",
    )


def _durable_effect_snapshot(session: RuntimeSession) -> dict[str, Any]:
    """Stable pre-effect fingerprint; intentionally excludes updated_at noise."""

    return {
        "session_status": session.status.value,
        "nodes": {
            key: {
                "status": node.status.value,
                "attempts": tuple(
                    {
                        "id": attempt.id,
                        "status": attempt.status.value,
                        "lease_mode": attempt.lease_mode.value,
                        "lease_token": attempt.lease_token,
                        "lease_owner": attempt.lease_owner,
                        "last_heartbeat_at": attempt.last_heartbeat_at,
                        "lease_expires_at": attempt.lease_expires_at,
                        "admitted_outcome_digest": attempt.admitted_outcome_digest,
                        "committed_gate_result_id": (
                            attempt.committed_gate_result.id
                            if attempt.committed_gate_result is not None
                            else None
                        ),
                        "transition_authorizations": tuple(
                            authorization.digest
                            for authorization in attempt.transition_authorizations
                        ),
                        "tool_execution_ids": tuple(
                            (tool.id, tool.status.value) for tool in attempt.tool_executions
                        ),
                    }
                    for attempt in node.attempts
                ),
                "gates": tuple(
                    {
                        "result_id": gate.result.id,
                        "facts": tuple(
                            (item.evaluator_ref, item.category.value, item.status.value)
                            for item in gate.result.evaluator_results
                        ),
                        "disposition": gate.result.disposition.value,
                        "proposal_digest": gate.result.proposal_digest,
                        "decision": tuple(
                            {
                                "id": fact.id,
                                "resolution": fact.resolution,
                                "gate_id": fact.gate_id,
                                "proposal_digest": fact.proposal_digest,
                            }
                            for fact in session.decisions
                            if fact.gate_id == gate.result.id
                        ),
                    }
                    for gate in node.gates
                ),
            }
            for key, node in sorted(session.nodes.items())
        },
        "effect_requests": tuple(sorted(session.effect_requests)),
        "durable_interactions": tuple(sorted(session.durable_interactions)),
        "interaction_log_ids": tuple(
            item.get("id")
            for item in session.metadata.get("interaction_log", ())
            if isinstance(item, dict)
        ),
        "committed_session_transition": (
            session.committed_session_transition.authorization.digest
            if session.committed_session_transition is not None
            else None
        ),
    }


def _assert_admitted_invocation_or_pre_effect_rejection(
    *,
    provider: MockProvider,
    result: WorkerRunResult,
    admitted_role: str,
    admitted_system: str,
    before: dict[str, Any],
    after: RuntimeSession,
) -> None:
    invocations = provider.invocations
    if invocations:
        assert len(invocations) == 1
        assert invocations[0]["role"] == admitted_role
        assert invocations[0]["system"] == admitted_system
        return

    assert result.status == "error"
    assert result.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert result.error_type in {
        "GoalExecutionBindingError",
        "StaticExecutionBindingError",
    }
    error = (result.error or "").lower()
    assert any(
        token in error
        for token in ("binding", "digest", "mismatch", "authoritative", "workflow")
    ), result
    assert _durable_effect_snapshot(after) == before


@pytest.mark.asyncio
async def test_r01_static_resume_cannot_execute_current_workflow_b(
    tmp_path: Path,
) -> None:
    """Persist A, replace the same workflow path with B, then resume publicly."""

    workflow = tmp_path / "workflow.yaml"
    prompts = tmp_path / "prompts.yaml"
    store_path = tmp_path / "sessions.sqlite"
    _write_static_workflow(workflow, role="role_a", config_marker="CONFIG_A")
    _write_prompts(prompts, role_a="SYSTEM_A", role_b="SYSTEM_B")

    session = await create_queued_session(
        workflow,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    assert session.workflow_blueprint.node_spec("work").role == "role_a"
    assert session.workflow_blueprint.node_spec("work").config["wp0_marker"] == "CONFIG_A"
    before = _durable_effect_snapshot(session)

    _write_static_workflow(workflow, role="role_b", config_marker="CONFIG_B")
    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    result = await run_queued_session_once(
        workflow,
        session_id=session.id,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    after = await SqliteSessionStore(store_path).get(session.id)
    assert after is not None

    invocations = worker_provider.invocations
    if invocations and invocations[0]["role"] == "role_b":
        assert invocations[0]["system"] == "SYSTEM_B"
        assert len(after.nodes["work"].attempts) == 1
        pytest.xfail(
            "R-01 reproduced: fresh worker executed current workflow B for session A"
        )

    _assert_admitted_invocation_or_pre_effect_rejection(
        provider=worker_provider,
        result=result,
        admitted_role="role_a",
        admitted_system="SYSTEM_A",
        before=before,
        after=after,
    )


@pytest.mark.asyncio
async def test_r02_static_resume_cannot_execute_changed_external_prompt(
    tmp_path: Path,
) -> None:
    """Keep the admitted blueprint/digest stable while prompts.yaml drifts."""

    workflow = tmp_path / "workflow.yaml"
    prompts = tmp_path / "prompts.yaml"
    store_path = tmp_path / "sessions.sqlite"
    _write_static_workflow(workflow, role="writer", config_marker="UNCHANGED")
    _write_prompts(prompts, writer="PROMPT_A")

    session = await create_queued_session(
        workflow,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    admitted_digest = session.workflow_digest
    before = _durable_effect_snapshot(session)

    _write_prompts(prompts, writer="PROMPT_B")
    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    result = await run_queued_session_once(
        workflow,
        session_id=session.id,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    after = await SqliteSessionStore(store_path).get(session.id)
    assert after is not None
    assert after.workflow_digest == admitted_digest

    invocations = worker_provider.invocations
    if invocations and invocations[0]["system"] == "PROMPT_B":
        assert invocations[0]["role"] == "writer"
        assert len(after.nodes["work"].attempts) == 1
        pytest.xfail(
            "R-02 reproduced: unchanged workflow digest executed changed prompts.yaml"
        )

    _assert_admitted_invocation_or_pre_effect_rejection(
        provider=worker_provider,
        result=result,
        admitted_role="writer",
        admitted_system="PROMPT_A",
        before=before,
        after=after,
    )


@pytest.mark.asyncio
async def test_r03_goal_worker_cannot_override_admitted_runtime_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker flags must match profile A, not create B after admission."""

    store_path = tmp_path / "sessions.sqlite"
    admitted_memory_path = tmp_path / "admitted-memory.sqlite"
    worker_memory_path = tmp_path / "worker-memory.sqlite"
    creator_provider = MockProvider(scripted=[_plan_turn()])
    session = await create_queued_goal_session(
        GoalSpec(objective="Keep the admitted runtime profile"),
        provider=creator_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        enable_episodic_memory=False,
        enable_agent_memory=False,
        memory_store_kind="sqlite",
        memory_store_path=admitted_memory_path,
        max_tool_rounds=4,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    before = _durable_effect_snapshot(session)

    captured: list[dict[str, Any]] = []
    real_builder = runtime_module.build_goal_runtime_bundle

    def capture_builder(**kwargs: Any):
        captured.append(dict(kwargs))
        return real_builder(**kwargs)

    monkeypatch.setattr(runtime_module, "build_goal_runtime_bundle", capture_builder)
    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    result = await run_queued_goal_session_once(
        session_id=session.id,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        enable_episodic_memory=True,
        enable_agent_memory=True,
        memory_store_kind="sqlite",
        memory_store_path=worker_memory_path,
        max_tool_rounds=12,
        max_decision_rounds=9,
        decision_rounds_threshold=1,
    )
    after = await SqliteSessionStore(store_path).get(session.id)
    assert after is not None

    if captured:
        effective = captured[-1]
        worker_override_observed = (
            effective["enable_episodic_memory"] is True
            and effective["enable_agent_memory"] is True
            and effective["memory_store_path"] == worker_memory_path
            and effective["max_tool_rounds"] == 12
            and effective["max_decision_rounds"] == 9
        )
        if worker_override_observed:
            assert worker_provider.invocations
            pytest.xfail(
                "R-03 reproduced: worker flags replaced/OR-merged admitted profile A"
            )
        assert effective["enable_episodic_memory"] is False
        assert effective["enable_agent_memory"] is False
        assert effective["memory_store_kind"] == "sqlite"
        assert effective["memory_store_path"] == admitted_memory_path
        assert effective["max_tool_rounds"] == 4
        assert effective["max_decision_rounds"] == 4
        return

    assert not worker_provider.invocations
    _assert_admitted_invocation_or_pre_effect_rejection(
        provider=worker_provider,
        result=result,
        admitted_role="writer",
        admitted_system="",
        before=before,
        after=after,
    )
    assert after == session


@pytest.mark.asyncio
async def test_r04_omitted_goal_defaults_cannot_drift_on_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate a new process default after admission omitted all flags.

    Four tool rounds are the admitted code default at session creation; the
    decision budget has no default and is admitted explicitly (ADR-0014 D7).
    The wrapper models a later worker build whose defaults became nine and
    seven; it still delegates to the real production builder and runs the
    public queued entrypoint.
    """

    store_path = tmp_path / "sessions.sqlite"
    session = await create_queued_goal_session(
        GoalSpec(objective="Keep the creation-time defaults"),
        provider=MockProvider(scripted=[_plan_turn()]),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    assert session.metadata.get("runtime_overrides") is None
    before = _durable_effect_snapshot(session)

    captured: list[dict[str, Any]] = []
    real_builder = runtime_module.build_goal_runtime_bundle

    def future_default_builder(**kwargs: Any):
        if kwargs.get("max_tool_rounds") is None:
            kwargs["max_tool_rounds"] = 9
        if kwargs.get("max_decision_rounds") is None:
            kwargs["max_decision_rounds"] = 7
        captured.append(dict(kwargs))
        return real_builder(**kwargs)

    monkeypatch.setattr(
        runtime_module,
        "build_goal_runtime_bundle",
        future_default_builder,
    )
    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    result = await run_queued_goal_session_once(
        session_id=session.id,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
    )
    after = await SqliteSessionStore(store_path).get(session.id)
    assert after is not None

    if (
        captured
        and captured[-1]["max_tool_rounds"] == 9
        and captured[-1]["max_decision_rounds"] == 7
    ):
        assert worker_provider.invocations
        pytest.xfail(
            "R-04 reproduced: omitted durable value inherited a later worker default"
        )
    if captured:
        assert captured[-1]["max_tool_rounds"] == 4
        assert captured[-1]["max_decision_rounds"] == 4
        return
    assert not worker_provider.invocations
    _assert_admitted_invocation_or_pre_effect_rejection(
        provider=worker_provider,
        result=result,
        admitted_role="writer",
        admitted_system="",
        before=before,
        after=after,
    )


@pytest.mark.asyncio
async def test_r05_goal_cache_cannot_execute_pre_revision_agent(
    tmp_path: Path,
) -> None:
    """An external Control revision must invalidate session-id-only cache A."""

    store = SqliteSessionStore(tmp_path / "sessions.sqlite")
    provider = MockProvider(
        scripted=[_plan_turn(role="role_a"), ScriptedTurn(content='{"done": true}')]
    )
    bundle = build_goal_runtime_bundle(
        provider=provider,
        env_file=None,
        session_store=store,
        planner_name="model",
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    session = await bundle.agent.start_goal(GoalSpec(objective="Honor Control revision"))
    admitted_digest = session.workflow_digest
    state = GoalSessionState(bundle.control)
    revised = state.plan_from_session(session).apply_delta(
        PlanDelta(
            update_tasks=(PlanTaskSpec(key="work", role="role_b"),),
            rationale="external authoritative role revision",
        ),
    )
    # The external revision is an admitted orchestrator decision committed by
    # Control while the cached agent A still exists.
    await bundle.service.mark_session_running(session.id)
    reserved = await bundle.control.reserve_decision_round(session.id)
    await bundle.control.consume_orchestrator_decision(
        session.id,
        OrchestratorDecision(
            round=reserved.decision_rounds_used,
            trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
            expected_base_digest=admitted_digest,
            delta_digest="sha256:" + "d" * 64,
            revision=revised.to_goal_workflow_proposal(),
        ),
    )
    authoritative = await bundle.service.get_session(session.id)
    assert authoritative.workflow_digest != admitted_digest
    assert revised.tasks[0].role == "role_b"
    before = _durable_effect_snapshot(authoritative)
    invocation_offset = len(provider.invocations)

    error: Exception | None = None
    try:
        await bundle.agent.run_session(session.id)
    except Exception as exc:  # typed pre-effect rejection is an allowed repair
        error = exc
    after = await bundle.service.get_session(session.id)
    execution_invocations = provider.invocations[invocation_offset:]

    if execution_invocations and execution_invocations[0]["role"] == "role_a":
        assert len(after.nodes["work"].attempts) == 1
        pytest.xfail(
            "R-05 reproduced: session-id cache executed role A after Control admitted B"
        )
    if execution_invocations:
        assert execution_invocations[0]["role"] == "role_b"
        return
    assert error is not None
    assert any(
        token in str(error).lower()
        for token in ("binding", "digest", "mismatch", "authoritative", "workflow")
    )
    assert _durable_effect_snapshot(after) == before


@pytest.mark.asyncio
async def test_r06_cross_runtime_resume_preserves_prior_facts_and_semantics(
    tmp_path: Path,
) -> None:
    """A second runtime may not switch semantics after a committed gate halt."""

    workflow = tmp_path / "workflow.yaml"
    prompts = tmp_path / "prompts.yaml"
    store_path = tmp_path / "sessions.sqlite"
    contract_ref = "wp0.execution-sot.review"
    profile_ref = "wp0.execution-sot.profile"
    registry = GateRegistry(
        [
            FixedFactEvaluator(
                GateContract(ref=contract_ref, applies_to_nodes=("review",))
            )
        ],
        profile_ref=profile_ref,
    )
    _write_two_node_gate_workflow(
        workflow,
        second_role="finisher_a",
        gate_registry=registry,
    )
    _write_gate_registry(
        tmp_path / "gates.py",
        profile_ref=profile_ref,
        contract_ref=contract_ref,
    )
    _write_prompts(
        prompts,
        reviewer="REVIEW_PROMPT",
        finisher_a="FINISH_A",
        finisher_b="FINISH_B",
    )
    session = await create_queued_session(
        workflow,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    first_provider = MockProvider(scripted=[ScriptedTurn(content='{"review": true}')])
    halted = await run_queued_session_once(
        workflow,
        session_id=session.id,
        provider=first_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    assert halted.status == "waiting_gate"
    at_gate = await SqliteSessionStore(store_path).get(session.id)
    assert at_gate is not None
    gate = at_gate.nodes["review"].latest_gate()
    assert gate is not None

    _write_two_node_gate_workflow(
        workflow,
        second_role="finisher_b",
        gate_registry=registry,
    )
    second_provider = MockProvider(scripted=[ScriptedTurn(content='{"finish": true}')])
    second_bundle = build_runtime_bundle(
        workflow,
        provider=second_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    # G2: the decision is a Control fact, submitted without any runtime binding;
    # the second runtime's semantics are checked when it executes.
    await second_bundle.control.submit_decision(
        session.id,
        HumanDecision(
            gate_id=gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=(gate.name,),
            actor="reviewer",
        ),
    )
    decided = await SqliteSessionStore(store_path).get(session.id)
    assert decided is not None
    before = _durable_effect_snapshot(decided)
    error: Exception | None = None
    try:
        await second_bundle.agent.run_session(session.id)
    except Exception as exc:  # typed pre-effect rejection is an allowed repair
        error = exc
    after = await SqliteSessionStore(store_path).get(session.id)
    assert after is not None

    invocations = second_provider.invocations
    if invocations and invocations[0]["role"] == "finisher_b":
        assert invocations[0]["system"] == "FINISH_B"
        assert len(after.nodes["finish"].attempts) == 1
        pytest.xfail(
            "R-06 reproduced: second runtime changed semantics after a durable gate halt"
        )
    if invocations:
        assert invocations[0]["role"] == "finisher_a"
        assert invocations[0]["system"] == "FINISH_A"
        return
    assert isinstance(error, StaticExecutionBindingError)
    assert _durable_effect_snapshot(after) == before
    assert after == decided
    assert after.nodes["finish"].attempts == at_gate.nodes["finish"].attempts


@pytest.mark.asyncio
async def test_r07_static_corrupt_digest_rejects_without_durable_pollution(
    tmp_path: Path,
) -> None:
    """Static resume must validate persisted blueprint against its digest."""

    workflow = tmp_path / "workflow.yaml"
    prompts = tmp_path / "prompts.yaml"
    store_path = tmp_path / "sessions.sqlite"
    _write_static_workflow(workflow, role="writer", config_marker="ORIGINAL")
    _write_prompts(prompts, writer="PROMPT_A")
    session = await create_queued_session(
        workflow,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    store = SqliteSessionStore(store_path)
    corrupted = await store.get(session.id)
    assert corrupted is not None
    corrupted.workflow_blueprint = corrupted.workflow_blueprint.model_copy(
        update={"name": "corrupted-authoritative-blueprint"}
    )
    await store.put(corrupted)
    before = _durable_effect_snapshot(corrupted)

    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    result = await run_queued_session_once(
        workflow,
        session_id=session.id,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    after = await store.get(session.id)
    assert after is not None

    if worker_provider.invocations:
        assert len(after.nodes["work"].attempts) == 1
        pytest.xfail(
            "R-07 reproduced: static worker ran despite corrupt blueprint/digest binding"
        )
    assert worker_provider.invocations == []
    assert result.status == "error"
    assert result.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert result.error_type == "StaticExecutionBindingError"
    assert any(
        token in (result.error or "").lower()
        for token in ("binding", "digest", "mismatch", "authoritative", "workflow")
    )
    assert _durable_effect_snapshot(after) == before


@pytest.mark.asyncio
async def test_r07_goal_corrupt_digest_guard_is_already_pre_effect(
    tmp_path: Path,
) -> None:
    """Reusable baseline: fresh goal recovery already rejects corruption."""

    store_path = tmp_path / "sessions.sqlite"
    session = await create_queued_goal_session(
        GoalSpec(objective="Reject corrupt authoritative goal workflow"),
        provider=MockProvider(scripted=[_plan_turn()]),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    store = SqliteSessionStore(store_path)
    corrupted = await store.get(session.id)
    assert corrupted is not None
    corrupted.workflow_blueprint = corrupted.workflow_blueprint.model_copy(
        update={"name": "corrupted-authoritative-blueprint"}
    )
    await store.put(corrupted)
    before = _durable_effect_snapshot(corrupted)
    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])

    result = await run_queued_goal_session_once(
        session_id=session.id,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        planner_name="model",
    )
    after = await store.get(session.id)
    assert after is not None

    assert result.status == "error"
    assert result.delivery_action is WorkerDeliveryAction.NACK_RETRY
    assert result.error_type == "GoalExecutionBindingError"
    assert "binding mismatch" in (result.error or "")
    assert "workflow digest" in (result.error or "")
    assert worker_provider.invocations == []
    assert _durable_effect_snapshot(after) == before


@pytest.mark.asyncio
async def test_r08_queue_metadata_cannot_supply_execution_semantics(
    tmp_path: Path,
) -> None:
    """Real QueueExecutionHost dispatches identity while ignoring semantic bait."""

    workflow = tmp_path / "workflow.yaml"
    prompts = tmp_path / "prompts.yaml"
    store_path = tmp_path / "sessions.sqlite"
    _write_static_workflow(workflow, role="role_a", config_marker="CONFIG_A")
    _write_prompts(prompts, role_a="SYSTEM_A", role_b="SYSTEM_B")
    session = await create_queued_session(
        workflow,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    worker_provider = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    bundle = build_runtime_bundle(
        workflow,
        provider=worker_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    queue = InMemoryQueueAdapter()
    await queue.enqueue(
        session.id,
        metadata={
            "workflow": "role_b",
            "workflow_digest": "sha256:delivery-bait",
            "prompt": "SYSTEM_B",
            "runtime_profile": {"max_tool_rounds": 999},
        },
    )

    result = await QueueExecutionHost(
        queue=queue,
        orchestrator=bundle.agent,
        worker_id="wp0-r08-worker",
    ).run_once(timeout=0.1)
    after = await SqliteSessionStore(store_path).get(session.id)
    assert after is not None

    assert result.delivery_action is WorkerDeliveryAction.ACK
    assert len(worker_provider.invocations) == 1
    assert worker_provider.invocations[0]["role"] == "role_a"
    assert worker_provider.invocations[0]["system"] == "SYSTEM_A"
    assert "runtime_profile" not in after.metadata
    assert after.workflow_digest == session.workflow_digest
