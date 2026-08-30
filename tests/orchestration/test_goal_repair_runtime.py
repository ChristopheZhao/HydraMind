"""Goal repair runtime boundary tests."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from hydramind.control import (
    AgentReport,
    ControlPlane,
    DecisionAction,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FeedbackRecord,
    Gate,
    GateDecisionInput,
    GateEvaluatorResult,
    GatePolicyMode,
    GateVerdict,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeState,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionService,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.gating import GateContract, GateRegistry
from hydramind.orchestration.goal_repair_runtime import (
    GoalRepairRuntime,
    repair_decision_for_delta,
)
from hydramind.orchestration.planning import PlanDelta, PlanTaskSpec


class FakeResumer:
    def __init__(self, decision: RuntimeDecision) -> None:
        self._decision = decision
        self.decisions: list[GateDecisionInput] = []

    async def resume_session(
        self,
        session_id: str,
        decision: GateDecisionInput,
    ) -> RuntimeDecision:
        del session_id
        self.decisions.append(decision)
        return self._decision


class _FailedVerifierEvaluator:
    name = "failed_verifier"
    contract = GateContract(ref="test.goal-repair.failed-verifier")

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session, node
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            verdict=GateVerdict.REQUIRES_DECISION,
            consumed_verifier_result_ids=tuple(
                item.result_id for item in outcome.verifier_evidence
            ),
            feedback=outcome.report.feedback,
            reason_code="verifier_failed",
        )


@pytest.mark.asyncio
async def test_prepare_replan_decision_uses_gate_feedback_without_choosing_plan() -> None:
    control, session_id, gate = await _session_with_gate(
        "write the missing report"
    )
    feedback_seen: list[tuple[str, ...]] = []

    async def revise_goal_session(
        requested_session_id: str,
        feedback: tuple[str, ...],
    ) -> PlanDelta:
        assert requested_session_id == session_id
        feedback_seen.append(feedback)
        return PlanDelta(
            add_tasks=(PlanTaskSpec(key="write_report", role="writer"),),
            feedback_refs=feedback,
        )

    runtime = GoalRepairRuntime(
        control=control,
        revise_goal_session=revise_goal_session,
        agent_for_session=_unused_agent_for_session,
    )

    prepared = await runtime.prepare_gate_decision(
        session_id,
        GateDecisionInput(
            gate_id=gate.id,
            action=DecisionAction.REPLAN,
            payload={"feedback": "operator requested replan"},
        ),
    )

    assert prepared.action is DecisionAction.REPLAN
    assert feedback_seen == [
        (
            "operator requested replan",
            "artifact.exists: write the missing report",
            "artifact.exists: verifier proof failed",
        )
    ]


@pytest.mark.asyncio
async def test_auto_repair_replans_without_approving_failed_gate() -> None:
    control, session_id, gate = await _session_with_gate(
        "write the missing report"
    )
    feedback_seen: list[tuple[str, ...]] = []
    complete = RuntimeDecision(
        kind=RuntimeDecisionKind.COMPLETE,
        session_id=session_id,
        node_key="",
        node_status=NodeStatus.COMPLETED,
    )
    resumer = FakeResumer(complete)

    async def revise_goal_session(
        requested_session_id: str,
        feedback: tuple[str, ...],
    ) -> PlanDelta:
        assert requested_session_id == session_id
        feedback_seen.append(feedback)
        return PlanDelta(
            add_tasks=(PlanTaskSpec(key="use_image_generate", role="executor"),),
            feedback_refs=feedback,
        )

    runtime = GoalRepairRuntime(
        control=control,
        revise_goal_session=revise_goal_session,
        agent_for_session=_agent_factory(resumer),
        max_repair_attempts=1,
    )

    repaired = await runtime.maybe_auto_repair(
        session_id,
        _awaiting_gate(session_id, gate),
    )

    assert repaired.kind is RuntimeDecisionKind.COMPLETE
    assert feedback_seen == [
        (
            "artifact.exists: write the missing report",
            "artifact.exists: verifier proof failed",
        )
    ]
    assert len(resumer.decisions) == 1
    assert resumer.decisions[0].action is DecisionAction.REPLAN
    assert resumer.decisions[0].payload == {
        "feedback": [
            "artifact.exists: write the missing report",
            "artifact.exists: verifier proof failed",
        ]
    }


@pytest.mark.asyncio
async def test_repair_delta_can_only_request_replan() -> None:
    _control, _session_id, gate = await _session_with_gate(
        "write the missing report"
    )
    delta = PlanDelta(
        add_tasks=(PlanTaskSpec(key="retry", role="writer"),),
        feedback_refs=("quality proof failed",),
    )

    decision = repair_decision_for_delta(gate, delta)

    assert decision.action is DecisionAction.REPLAN
    assert decision.payload == {"feedback": ["quality proof failed"]}


@pytest.mark.asyncio
async def test_auto_repair_empty_delta_surfaces_gate_without_resuming() -> None:
    control, session_id, gate = await _session_with_gate(
        "write the missing report"
    )
    feedback_seen: list[tuple[str, ...]] = []

    async def revise_goal_session(
        requested_session_id: str,
        feedback: tuple[str, ...],
    ) -> PlanDelta:
        assert requested_session_id == session_id
        feedback_seen.append(feedback)
        return PlanDelta(feedback_refs=feedback)

    awaiting = _awaiting_gate(session_id, gate)
    resumer = FakeResumer(awaiting)
    runtime = GoalRepairRuntime(
        control=control,
        revise_goal_session=revise_goal_session,
        agent_for_session=_agent_factory(resumer),
        max_repair_attempts=1,
    )

    repaired = await runtime.maybe_auto_repair(session_id, awaiting)

    assert repaired is awaiting
    assert resumer.decisions == []
    assert feedback_seen == [
        (
            "artifact.exists: write the missing report",
            "artifact.exists: verifier proof failed",
        )
    ]


@pytest.mark.asyncio
async def test_reserve_auto_repair_attempt_is_durable_and_control_owned() -> None:
    # One shared durable store; service/control-plane are the only mutators.
    store = InMemorySessionStore()
    service = SessionService(store)
    control = ControlPlane(service)
    session = await service.create_session(
        WorkflowBlueprint(
            name="repair-budget-durable",
            nodes=(WorkflowNodeSpec(key="work", role="writer"),),
        )
    )
    session_id = session.id

    # reserve up to max_attempts, then refuse beyond budget.
    assert await control.reserve_auto_repair_attempt(session_id, max_attempts=2) is True
    assert await control.reserve_auto_repair_attempt(session_id, max_attempts=2) is True
    assert await control.reserve_auto_repair_attempt(session_id, max_attempts=2) is False

    # The durable counter incremented and is persisted on the session.
    refetched = await service.get_session(session_id)
    assert refetched.auto_repair_attempts_used == 2
    assert await control.auto_repair_attempts_used(session_id) == 2

    # A FRESH control plane over the SAME store (worker restart) still sees the
    # budget exhausted — the cap is enforced from durable state, not in-process.
    fresh_service = SessionService(store)
    fresh_control = ControlPlane(fresh_service)
    assert (
        await fresh_control.reserve_auto_repair_attempt(session_id, max_attempts=2)
        is False
    )

    # max_attempts <= 0 never reserves.
    assert await control.reserve_auto_repair_attempt(session_id, max_attempts=0) is False


@pytest.mark.asyncio
async def test_auto_repair_budget_survives_runtime_restart() -> None:
    store = InMemorySessionStore()
    service = SessionService(store)
    registry = _failed_verifier_registry()
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    session = await service.create_session(
        WorkflowBlueprint(
            name="repair-budget-restart",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="writer",
                    gate_policy=_policy_for(registry),
                ),
            ),
        )
    )
    session_id = session.id
    gate = await _open_failed_gate(
        control,
        session_id,
        evaluator_ref="artifact.exists",
        message="write the missing report",
    )

    complete = RuntimeDecision(
        kind=RuntimeDecisionKind.COMPLETE,
        session_id=session_id,
        node_key="",
        node_status=NodeStatus.COMPLETED,
    )
    resumer = FakeResumer(complete)
    revise_calls: list[tuple[str, ...]] = []

    async def revise_goal_session(
        requested_session_id: str,
        feedback: tuple[str, ...],
    ) -> PlanDelta:
        del requested_session_id
        revise_calls.append(feedback)
        return PlanDelta(
            add_tasks=(PlanTaskSpec(key="use_image_generate", role="executor"),),
            feedback_refs=feedback,
        )

    # First runtime instance consumes the single allowed attempt.
    runtime = GoalRepairRuntime(
        control=control,
        revise_goal_session=revise_goal_session,
        agent_for_session=_agent_factory(resumer),
        max_repair_attempts=1,
    )
    repaired = await runtime.maybe_auto_repair(
        session_id,
        _awaiting_gate(session_id, gate),
    )
    assert repaired.kind is RuntimeDecisionKind.COMPLETE
    assert len(revise_calls) == 1
    assert await service.auto_repair_attempts_used(session_id) == 1

    # Simulate a worker restart: a FRESH runtime + control over the SAME store.
    # The durable budget is already exhausted, so no further repair is attempted
    # and the awaiting-gate decision is returned unchanged.
    fresh_service = SessionService(store)
    fresh_control = ControlPlane(fresh_service)
    fresh_resumer = FakeResumer(complete)

    async def must_not_revise(
        requested_session_id: str,
        feedback: tuple[str, ...],
    ) -> PlanDelta:
        del requested_session_id, feedback
        raise AssertionError("revise should not run once durable budget is exhausted")

    fresh_runtime = GoalRepairRuntime(
        control=fresh_control,
        revise_goal_session=must_not_revise,
        agent_for_session=_agent_factory(fresh_resumer),
        max_repair_attempts=1,
    )
    awaiting = _awaiting_gate(session_id, gate)
    after_restart = await fresh_runtime.maybe_auto_repair(session_id, awaiting)

    assert after_restart is awaiting
    assert fresh_resumer.decisions == []
    assert await fresh_service.auto_repair_attempts_used(session_id) == 1


async def _session_with_gate(
    message: str,
    *,
    evaluator_ref: str = "artifact.exists",
) -> tuple[ControlPlane, str, Gate]:
    service = SessionService(InMemorySessionStore())
    registry = _failed_verifier_registry()
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    session = await service.create_session(
        WorkflowBlueprint(
            name="goal-repair-runtime",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="writer",
                    gate_policy=_policy_for(registry),
                ),
            ),
        )
    )
    gate = await _open_failed_gate(
        control,
        session.id,
        evaluator_ref=evaluator_ref,
        message=message,
    )
    return control, session.id, gate


def _failed_verifier_registry() -> GateRegistry:
    return GateRegistry(
        (_FailedVerifierEvaluator(),),
        profile_ref="test.goal-repair-profile",
    )


def _policy_for(registry: GateRegistry) -> NodeGatePolicy:
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )


async def _open_failed_gate(
    control: ControlPlane,
    session_id: str,
    *,
    evaluator_ref: str,
    message: str,
) -> Gate:
    execution = await control.open_node_execution(
        session_id,
        "work",
        harness_id="goal-repair-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-goal-repair",
    )
    verifier = VerifierResult(
        evaluator_ref=evaluator_ref,
        evaluator_profile_ref="test.failed-verifier",
        evaluator_profile_version="1",
        evaluator_profile_digest="sha256:" + "1" * 64,
        task_contract_ref="workflow://goal-repair-runtime/work/task-contract",
        task_contract_digest="sha256:" + "2" * 64,
        proof_status=VerifierProofStatus.FAILED,
    )
    report = AgentReport(
        node_key="work",
        agent_id="goal-repair-test-agent",
        harness_id="goal-repair-test-harness",
        execution_id=execution.id,
        trace_id="trace-goal-repair",
        verifier_results=(verifier,),
        feedback=(
            FeedbackRecord(
                source=evaluator_ref,
                message=message,
                target_node_key="work",
                severity="error",
            ),
        ),
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key="work",
        execution_id=execution.id,
        trace_id="trace-goal-repair",
        harness_id="goal-repair-test-harness",
        report=report,
        verifier_evidence=(verifier,),
        proposed_transitions=(
            ProposedStateTransition(
                node_key="work",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    decision = await control.consume_execution_outcome(session_id, outcome)
    assert decision.gate is not None
    return decision.gate


def _awaiting_gate(session_id: str, gate: Gate) -> RuntimeDecision:
    return RuntimeDecision(
        kind=RuntimeDecisionKind.AWAIT_GATE,
        session_id=session_id,
        node_key=gate.node_key,
        node_status=NodeStatus.PENDING_GATE,
        gate=gate,
    )


def _agent_factory(
    resumer: FakeResumer,
) -> Callable[[str], Awaitable[FakeResumer]]:
    async def agent_for_session(session_id: str) -> FakeResumer:
        del session_id
        return resumer

    return agent_for_session


async def _unused_agent_for_session(session_id: str) -> FakeResumer:
    del session_id
    raise AssertionError("agent_for_session should not be called")
