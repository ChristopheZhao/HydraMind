"""P1 single-session concurrent DAG fan-out (max_concurrency) tests."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AttemptStatus,
    CheckCategory,
    CheckStatus,
    ControlPlane,
    EffectiveExecutionProfile,
    GateEvaluatorResult,
    GatePolicyMode,
    HumanDecision,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    NodeStatus,
    RuntimeDecisionKind,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import GateContract, GateEvaluator, GateRegistry
from hydramind.harness import (
    InvocationResult,
    Message,
    ModelHint,
    ModelProvider,
    StopReason,
    ToolCall,
    ToolSpec,
    Usage,
)
from hydramind.orchestration import (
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
)
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolContext, build_default_tool_registry


class _BarrierParallelProvider(ModelProvider):
    """Requires two sibling calls to overlap in flight before either returns."""

    name = "barrier-parallel-provider"

    def __init__(self, expected_parallel: int = 2) -> None:
        self._expected = expected_parallel
        self._arrived = 0
        self._barrier = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0
        self.calls: list[str] = []

    def resolve_model(
        self, role: str | None = None, model_hint: ModelHint = ModelHint.BALANCED
    ) -> str:
        del role, model_hint
        return "barrier-model"

    def context_limit(self, role: str | None = None) -> int:
        del role
        return 128_000

    async def complete(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        system: str | None = None,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
        max_tokens: int | None = None,
    ) -> InvocationResult:
        del tools, system, model_hint, max_tokens
        label = role or "unknown"
        self.calls.append(label)
        if label.startswith("branch"):
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self._arrived += 1
            if self._arrived >= self._expected:
                self._barrier.set()
            await asyncio.wait_for(self._barrier.wait(), timeout=5.0)
            self.in_flight -= 1
        return InvocationResult(
            provider_id=self.name,
            content=f"done:{label}",
            stop_reason=StopReason.END_TURN,
            usage=Usage(input_tokens=10, output_tokens=5),
            model_id="barrier-model",
        )


def _diamond_blueprint(
    *,
    subagent: bool = True,
    max_concurrency: int | None = 2,
    max_steps: int | None = None,
    tools: list[str] | None = None,
) -> WorkflowBlueprint:
    def _cfg(key: str, role: str) -> dict[str, Any]:
        node_tools = list(tools or [])
        if not subagent:
            return {"tools": node_tools} if node_tools else {}
        return {
            "execution_mode": "subagent",
            "tools": node_tools,
            "mas_agent": {"id": key, "role": role, "tools": node_tools},
        }

    return WorkflowBlueprint(
        name="diamond-fanout",
        max_concurrency=max_concurrency,
        max_steps=max_steps,
        nodes=(
            WorkflowNodeSpec(
                key="branch_a",
                role="branch_a",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=_cfg("branch_a", "branch_a"),
            ),
            WorkflowNodeSpec(
                key="branch_b",
                role="branch_b",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=_cfg("branch_b", "branch_b"),
            ),
            WorkflowNodeSpec(
                key="merge",
                role="merge",
                requires=("branch_a", "branch_b"),
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=_cfg("merge", "merge"),
            ),
        ),
    )


def _profile(
    *,
    max_concurrency: int | None = None,
    max_steps: int | None = None,
) -> EffectiveExecutionProfile:
    return EffectiveExecutionProfile(
        external_prompt_identity=PromptLibrary().canonical_identity(),
        max_concurrency=max_concurrency,
        max_steps=max_steps,
    )


@pytest.mark.asyncio
async def test_concurrent_fanout_executes_ready_siblings_in_true_parallel(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "fanout.sqlite"
    store = SqliteSessionStore(db_path)
    service = SessionService(store)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry((), profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref).to_gate_fn(),
    )
    provider = _BarrierParallelProvider(expected_parallel=2)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=_diamond_blueprint(subagent=True, max_concurrency=2),
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    final = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert final.status is SessionStatus.COMPLETED
    assert provider.max_in_flight == 2
    assert set(provider.calls[:2]) == {"branch_a", "branch_b"}
    assert provider.calls[2] == "merge"
    assert final.execution_steps_used == 3


@pytest.mark.asyncio
async def test_concurrent_fanout_with_parallel_tool_calls_has_no_store_conflict(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "fanout-tools.sqlite"
    store = SqliteSessionStore(db_path)
    service = SessionService(store)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry((), profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref).to_gate_fn(),
    )
    registry = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path / "artifacts", dry_run=True)
    )

    class _ParallelToolProvider(ModelProvider):
        name = "parallel-tool-provider"

        def __init__(self) -> None:
            self._seen: dict[str, int] = {}
            self._arrived = 0
            self._barrier = asyncio.Event()

        def resolve_model(
            self, role: str | None = None, model_hint: ModelHint = ModelHint.BALANCED
        ) -> str:
            del role, model_hint
            return "tool-model"

        def context_limit(self, role: str | None = None) -> int:
            del role
            return 128_000

        async def complete(
            self,
            messages: list[Message],
            *,
            tools: list[ToolSpec] | None = None,
            system: str | None = None,
            role: str | None = None,
            model_hint: ModelHint = ModelHint.BALANCED,
            max_tokens: int | None = None,
        ) -> InvocationResult:
            del messages, tools, system, model_hint, max_tokens
            label = role or "unknown"
            count = self._seen.get(label, 0)
            self._seen[label] = count + 1
            if label.startswith("branch") and count == 0:
                self._arrived += 1
                if self._arrived >= 2:
                    self._barrier.set()
                await asyncio.wait_for(self._barrier.wait(), timeout=5.0)
                await asyncio.sleep(0.04)
                return InvocationResult(
                    provider_id=self.name,
                    content="",
                    tool_calls=(
                        ToolCall(id=f"call-{label}", name="time.now", arguments={}),
                    ),
                    stop_reason=StopReason.TOOL_USE,
                    usage=Usage(input_tokens=5, output_tokens=3),
                    model_id="tool-model",
                )
            return InvocationResult(
                provider_id=self.name,
                content=f"final:{label}",
                stop_reason=StopReason.END_TURN,
                usage=Usage(input_tokens=6, output_tokens=4),
                model_id="tool-model",
            )

    class _ToolProv:
        def tools_for(self, node_key: str) -> list[ToolSpec]:
            del node_key
            return registry.specs_for(("time.now",))

    agent = OrchestratorAgent(
        provider=_ParallelToolProvider(),
        control=control,
        workflow=_diamond_blueprint(subagent=True, max_concurrency=2, tools=["time.now"]),
        tool_provider=_ToolProv(),
        tool_runner=registry,
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(
        session.id,
        execution_owner="worker-fanout",
        lease_ttl_seconds=60,
        lease_heartbeat_interval_seconds=0.01,
    )
    final = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert final.status is SessionStatus.COMPLETED
    for key in ("branch_a", "branch_b"):
        att = final.nodes[key].latest_attempt()
        assert att is not None
        assert len(att.tool_executions) == 1


@pytest.mark.asyncio
async def test_concurrent_fanout_clamps_batch_to_remaining_step_budget() -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry((), profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref).to_gate_fn(),
    )
    provider = MockProvider(
        scripted=[
            ScriptedTurn(content="a-done"),
            ScriptedTurn(content="never-runs"),
        ]
    )
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=_diamond_blueprint(subagent=True, max_concurrency=2, max_steps=1),
        max_concurrency=2,
        max_steps=1,
        effective_execution_profile=_profile(max_concurrency=2, max_steps=1),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    final = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.FAIL
    assert final.status is SessionStatus.FAILED
    assert final.execution_steps_used == 1
    assert final.nodes["branch_a"].status is NodeStatus.COMPLETED
    assert final.nodes["branch_b"].status is NodeStatus.QUEUED
    assert len(provider.invocations) == 1


@pytest.mark.asyncio
async def test_sibling_gate_halt_preserves_subagent_receipt_without_rerun() -> None:
    class _FailBranchAEvaluator(GateEvaluator):
        name = "branch_a_delivery"
        contract = GateContract(
            ref="test.branch_a.delivery",
            category=CheckCategory.DELIVERY,
            version="1",
            description="fail branch_a once until human accepts",
        )

        async def evaluate(
            self,
            session: Any,
            node: Any,
            outcome: Any,
        ) -> GateEvaluatorResult:
            del session, outcome
            if node.key == "branch_a":
                return GateEvaluatorResult(
                    evaluator_ref=self.name,
                    contract_ref=self.contract.ref,
                    contract_version=self.contract.version,
                    contract_digest=self.contract.digest,
                    category=CheckCategory.DELIVERY,
                    status=CheckStatus.FAILED,
                    reason_code="needs_human_review",
                )
            return GateEvaluatorResult(
                evaluator_ref=self.name,
                contract_ref=self.contract.ref,
                contract_version=self.contract.version,
                contract_digest=self.contract.digest,
                category=CheckCategory.DELIVERY,
                status=CheckStatus.PASSED,
                reason_code="ok",
            )

    gate_reg = GateRegistry(
        (_FailBranchAEvaluator(),),
        profile_ref="test.fanout.gate",
        profile_version="1",
    )
    gate_policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=gate_reg.profile.ref,
        profile_version=gate_reg.profile.version,
        profile_digest=gate_reg.profile.digest,
    )
    bp = WorkflowBlueprint(
        name="fanout-gate",
        max_concurrency=2,
        nodes=(
            WorkflowNodeSpec(
                key="branch_a",
                role="branch_a",
                gate_policy=gate_policy,
                config={
                    "execution_mode": "subagent",
                    "tools": [],
                    "mas_agent": {"id": "branch_a", "role": "branch_a", "tools": []},
                },
            ),
            WorkflowNodeSpec(
                key="branch_b",
                role="branch_b",
                gate_policy=gate_policy,
                config={
                    "execution_mode": "subagent",
                    "tools": [],
                    "mas_agent": {"id": "branch_b", "role": "branch_b", "tools": []},
                },
            ),
        ),
    )
    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(service, gate_fn=gate_reg.to_gate_fn())
    provider = _BarrierParallelProvider(expected_parallel=2)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=bp,
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    paused = await agent.run_session(session.id)
    assert paused.kind is RuntimeDecisionKind.AWAIT_GATE
    assert paused.gate is not None
    assert paused.node_key == "branch_a"

    # branch_b already executed in parallel and kept its durable receipt without a live lease.
    mid = await service.get_session(session.id)
    b_att = mid.nodes["branch_b"].latest_attempt()
    assert b_att is not None
    assert b_att.episode_receipt is not None
    assert b_att.lease_token is None

    # Human accepts branch_a; resuming must commit branch_b from receipt with ZERO extra model calls!
    await control.submit_decision(
        session.id,
        HumanDecision(
            gate_id=paused.gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=(paused.gate.result.evaluator_results[0].evaluator_ref,),
            actor="owner",
            reason="approved",
        ),
    )
    calls_before_resume = len(provider.calls)
    resumed = await agent.run_session(session.id)
    done = await service.get_session(session.id)

    assert resumed.kind is RuntimeDecisionKind.COMPLETE
    assert done.status is SessionStatus.COMPLETED
    assert len(provider.calls) == calls_before_resume


@pytest.mark.asyncio
async def test_yaml_and_worker_max_concurrency_binding(tmp_path: Path) -> None:
    wf = tmp_path / "fanout.yaml"
    store_path = tmp_path / "fanout-worker.sqlite"
    policy = BUILTIN_NO_GATE_POLICY
    wf.write_text(
        f"""
name: yaml-fanout
max_concurrency: 3
nodes:
  - key: a
    role: executor
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )
    bp = load_workflow_blueprint(wf)
    assert bp.max_concurrency == 3
    assert workflow_blueprint_digest(bp) != workflow_blueprint_digest(
        bp.model_copy(update={"max_concurrency": 1})
    )
    bundle = build_runtime_bundle(wf, provider=MockProvider(), env_file=None)
    assert bundle.effective_execution_profile.max_concurrency == 3

    # Static queued worker rejects mismatched max_concurrency.
    queued = await create_queued_session(
        wf,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
    )
    bad = await run_queued_session_once(
        wf,
        session_id=queued.id,
        provider=MockProvider(scripted=[ScriptedTurn(content="never")]),
        env_file=None,
        session_store_kind="sqlite",
        store_path=store_path,
        max_concurrency=1,
    )
    assert bad.status == "error"
    assert bad.error_type == "StaticExecutionBindingError"

    # Goal queued worker adopts admitted max_concurrency on omission and rejects mismatch.
    goal_db = tmp_path / "goal-fanout.sqlite"
    plan_json = json.dumps(
        {
            "tasks": [
                {"key": "t1", "role": "executor", "execution_mode": "direct"},
                {"key": "t2", "role": "executor", "execution_mode": "direct"},
            ]
        }
    )
    goal_sess = await create_queued_goal_session(
        GoalSpec(objective="parallel goal"),
        provider=MockProvider(scripted=[ScriptedTurn(content=plan_json)]),
        env_file=None,
        session_store_kind="sqlite",
        store_path=goal_db,
        planner_name="model",
        max_concurrency=2,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    bad_goal = await run_queued_goal_session_once(
        session_id=goal_sess.id,
        provider=MockProvider(),
        env_file=None,
        session_store_kind="sqlite",
        store_path=goal_db,
        planner_name="model",
        max_concurrency=4,
    )
    assert bad_goal.status == "error"
    assert bad_goal.error_type == "GoalExecutionBindingError"


@pytest.mark.asyncio
async def test_concurrent_fanout_clamps_to_one_under_budget_near() -> None:
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _proposal: None)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry((), profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref).to_gate_fn(),
    )
    provider = _BarrierParallelProvider(expected_parallel=1)
    # Autonomous session with max_decision_rounds=2, threshold=1 and 1 round used -> BUDGET_NEAR.
    from hydramind.control import GoalWorkflowProposal

    bp = _diamond_blueprint(subagent=True, max_concurrency=2)
    profile = EffectiveExecutionProfile(
        external_prompt_identity=PromptLibrary().canonical_identity(),
        max_concurrency=2,
        max_decision_rounds=2,
        decision_rounds_threshold=1,
    )
    session = await control.create_goal_session(
        GoalWorkflowProposal(goal={"objective": "near budget"}, blueprint=bp),
        orchestration=SessionOrchestration.AUTONOMOUS,
        effective_execution_profile=profile,
    )
    # Initial plan consumed round 1 -> remaining=1 == threshold -> BUDGET_NEAR.
    assert session.decision_rounds_remaining == 1

    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=bp,
        max_concurrency=2,
        effective_execution_profile=profile,
    )
    # Under BUDGET_NEAR, run_session skips fan-out, runs 1 node serially, and yields.
    decision = await agent.run_session(session.id)
    assert decision.kind is RuntimeDecisionKind.CONTINUE
    assert provider.max_in_flight == 1
    assert len(provider.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("subagent", [False, True])
async def test_sibling_fail_halt_cleans_up_uncommitted_sibling(subagent: bool) -> None:
    class _LegalityFailBranchAEvaluator(GateEvaluator):
        name = "branch_a_legality"
        contract = GateContract(
            ref="test.branch_a.legality",
            category=CheckCategory.LEGALITY,
            version="1",
            description="legality failure on branch_a ends session with FAIL",
        )

        async def evaluate(
            self,
            session: Any,
            node: Any,
            outcome: Any,
        ) -> GateEvaluatorResult:
            del session, outcome
            if node.key == "branch_a":
                return GateEvaluatorResult(
                    evaluator_ref=self.name,
                    contract_ref=self.contract.ref,
                    contract_version=self.contract.version,
                    contract_digest=self.contract.digest,
                    category=CheckCategory.LEGALITY,
                    status=CheckStatus.FAILED,
                    reason_code="policy_violation",
                )
            return GateEvaluatorResult(
                evaluator_ref=self.name,
                contract_ref=self.contract.ref,
                contract_version=self.contract.version,
                contract_digest=self.contract.digest,
                category=CheckCategory.LEGALITY,
                status=CheckStatus.PASSED,
                reason_code="ok",
            )

    gate_reg = GateRegistry(
        (_LegalityFailBranchAEvaluator(),),
        profile_ref="test.fanout.legality",
        profile_version="1",
    )
    gate_policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=gate_reg.profile.ref,
        profile_version=gate_reg.profile.version,
        profile_digest=gate_reg.profile.digest,
    )

    def _cfg(key: str) -> dict[str, Any]:
        if not subagent:
            return {"tools": []}
        return {
            "execution_mode": "subagent",
            "tools": [],
            "mas_agent": {"id": key, "role": key, "tools": []},
        }

    bp = WorkflowBlueprint(
        name="fanout-legality-fail",
        max_concurrency=2,
        nodes=(
            WorkflowNodeSpec(key="branch_a", role="branch_a", gate_policy=gate_policy, config=_cfg("branch_a")),
            WorkflowNodeSpec(key="branch_b", role="branch_b", gate_policy=gate_policy, config=_cfg("branch_b")),
        ),
    )
    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(service, gate_fn=gate_reg.to_gate_fn())
    provider = _BarrierParallelProvider(expected_parallel=2)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=bp,
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    final = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.FAIL
    assert final.status is SessionStatus.FAILED
    b_node = final.nodes["branch_b"]
    b_att = b_node.latest_attempt()
    assert b_att is not None
    assert b_att.status is AttemptStatus.ABORTED
    assert b_node.status is NodeStatus.QUEUED
    assert b_att.lease_token is None


@pytest.mark.asyncio
async def test_sibling_await_gate_requeues_uncommitted_direct_sibling() -> None:
    class _FailBranchADelivery(GateEvaluator):
        name = "branch_a_direct_delivery"
        contract = GateContract(
            ref="test.branch_a.direct_delivery",
            category=CheckCategory.DELIVERY,
            version="1",
            description="halt branch_a for human review",
        )

        async def evaluate(
            self,
            session: Any,
            node: Any,
            outcome: Any,
        ) -> GateEvaluatorResult:
            del session, outcome
            status = CheckStatus.FAILED if node.key == "branch_a" else CheckStatus.PASSED
            return GateEvaluatorResult(
                evaluator_ref=self.name,
                contract_ref=self.contract.ref,
                contract_version=self.contract.version,
                contract_digest=self.contract.digest,
                category=CheckCategory.DELIVERY,
                status=status,
                reason_code="needs_review" if status is CheckStatus.FAILED else "ok",
            )

    gate_reg = GateRegistry(
        (_FailBranchADelivery(),),
        profile_ref="test.fanout.direct_gate",
        profile_version="1",
    )
    gate_policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=gate_reg.profile.ref,
        profile_version=gate_reg.profile.version,
        profile_digest=gate_reg.profile.digest,
    )
    bp = WorkflowBlueprint(
        name="fanout-direct-gate",
        max_concurrency=2,
        nodes=(
            WorkflowNodeSpec(key="branch_a", role="branch_a", gate_policy=gate_policy),
            WorkflowNodeSpec(key="branch_b", role="branch_b", gate_policy=gate_policy),
        ),
    )
    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(service, gate_fn=gate_reg.to_gate_fn())
    provider = _BarrierParallelProvider(expected_parallel=2)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=bp,
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    paused = await agent.run_session(session.id)
    mid = await service.get_session(session.id)

    assert paused.kind is RuntimeDecisionKind.AWAIT_GATE
    assert mid.nodes["branch_b"].status is NodeStatus.QUEUED
    b_att = mid.nodes["branch_b"].latest_attempt()
    assert b_att is not None
    assert b_att.status is AttemptStatus.ABORTED


@pytest.mark.asyncio
async def test_sibling_exception_during_gather_and_open_aborts_cleanly() -> None:
    # 1. Runtime exception in one sibling during asyncio.gather aborts both cleanly.
    class _CrashBranchBProvider(_BarrierParallelProvider):
        async def complete(
            self,
            messages: list[Message],
            *,
            tools: list[ToolSpec] | None = None,
            system: str | None = None,
            role: str | None = None,
            model_hint: ModelHint = ModelHint.BALANCED,
            max_tokens: int | None = None,
        ) -> InvocationResult:
            if role == "branch_b":
                raise RuntimeError("branch_b crashed")
            return await super().complete(
                messages,
                tools=tools,
                system=system,
                role=role,
                model_hint=model_hint,
                max_tokens=max_tokens,
            )

    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry((), profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref).to_gate_fn(),
    )
    agent = OrchestratorAgent(
        provider=_CrashBranchBProvider(expected_parallel=1),
        control=control,
        workflow=_diamond_blueprint(subagent=False, max_concurrency=2),
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError, match="branch_b crashed"):
        await agent.run_session(session.id)
    after = await service.get_session(session.id)
    for key in ("branch_a", "branch_b"):
        assert after.nodes[key].status is NodeStatus.QUEUED
        att = after.nodes[key].latest_attempt()
        assert att is not None and att.status is AttemptStatus.ABORTED

    # 2. Failure while opening sibling #2 aborts already-opened sibling #1.
    store2 = InMemorySessionStore()
    service2 = SessionService(store2)
    control2 = ControlPlane(
        service2,
        gate_fn=GateRegistry((), profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref).to_gate_fn(),
    )
    orig_open = control2.open_node_execution
    open_calls = 0

    async def _fail_second_open(*args: Any, **kwargs: Any) -> Any:
        nonlocal open_calls
        open_calls += 1
        if open_calls == 2:
            raise RuntimeError("open sibling 2 boom")
        return await orig_open(*args, **kwargs)

    control2.open_node_execution = _fail_second_open  # type: ignore[method-assign]
    agent2 = OrchestratorAgent(
        provider=MockProvider(),
        control=control2,
        workflow=_diamond_blueprint(subagent=False, max_concurrency=2),
        max_concurrency=2,
        effective_execution_profile=_profile(max_concurrency=2),
    )
    session2 = await agent2.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError, match="open sibling 2 boom"):
        await agent2.run_session(session2.id)
    after2 = await service2.get_session(session2.id)
    assert after2.nodes["branch_a"].status is NodeStatus.QUEUED
    a_att = after2.nodes["branch_a"].latest_attempt()
    assert a_att is not None and a_att.status is AttemptStatus.ABORTED
    assert after2.nodes["branch_b"].attempts == []
