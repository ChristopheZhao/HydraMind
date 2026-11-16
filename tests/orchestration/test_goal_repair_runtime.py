"""Orchestrator decision boundary tests (ADR-0014 M1: D3a, D5, D6, D7, D4 mode)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel

import hydramind.orchestration.goal_repair_runtime as goal_repair_runtime
import hydramind.orchestration.planning_diagnostics as planning_diagnostics
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ArtifactVerificationEvidence,
    CheckCategory,
    CheckStatus,
    ControlPlane,
    DecisionActorKind,
    DecisionRefusedError,
    DurableInteraction,
    DurableProtocolOutcome,
    DurableTurn,
    EffectiveExecutionProfile,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    FeedbackRecord,
    Gate,
    GateEvaluatorResult,
    GatePolicyMode,
    GateRoute,
    GoalWorkflowProposal,
    HumanDecision,
    InMemorySessionStore,
    InvalidTransitionError,
    NodeGatePolicy,
    NodeResolution,
    NodeState,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionKind,
    OrchestratorDecisionTrigger,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    TaskContract,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.interaction_state import (
    InteractionStatus,
    TurnStatus,
    canonical_child_request_digest,
)
from hydramind.control.verifier_contracts import (
    ARTIFACT_PROFILE_REF,
    PROVENANCE_PROFILE_REF,
    expected_verifier_profile,
    persisted_contract_provenance,
)
from hydramind.gating import (
    GateContract,
    GateRegistry,
    SchemaCheckEvaluator,
    VerifierFeedbackEvaluator,
)
from hydramind.harness import ProviderFailure, ProviderFailureKind, ProviderInvocationError
from hydramind.mas import CoordinatorOutcome
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    ExecutionPlan,
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    ModelGoalPlanner,
    OrchestratorAgent,
    PlanDelta,
    PlanTaskSpec,
)
from hydramind.orchestration.builtin_prompts.planner import render_revise_plan_prompt
from hydramind.orchestration.goal_repair import (
    COORDINATOR_SUMMARY_MAX_CHARS,
    MAX_TURN_FACTS,
    NODE_OUTPUT_SUMMARY_MAX_CHARS,
    TRUNCATION_MARKER,
    DecisionRequest,
    ReplanNodeFacts,
    feedback_for_replan,
    node_facts_for_replan,
    returned_node_facts,
)
from hydramind.orchestration.goal_repair_runtime import decision_trigger
from hydramind.orchestration.goal_session_state import GoalSessionState
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.testing import MockProvider, ScriptedTurn
from tests.gate_facts import FixedFactEvaluator
from tests.goal_control import goal_execution_profile, goal_session_service

_DIGEST = "sha256:" + "d" * 64


class _FailedVerifierEvaluator:
    name = "failed_verifier"
    contract = GateContract(ref="hydramind.gate.verifier_feedback")

    def __init__(self, status: CheckStatus = CheckStatus.FAILED) -> None:
        self.status = status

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
            category=self.contract.category,
            status=self.status,
            consumed_verifier_result_ids=tuple(
                item.result_id for item in outcome.verifier_evidence
            ),
            feedback=outcome.report.feedback,
            reason_code="verifier_failed",
        )


class CountingPlanner:
    """Deterministic orchestrator double that records every invocation."""

    def __init__(
        self,
        *,
        revise: PlanDelta | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.initial_calls = 0
        self.requests: list[DecisionRequest] = []
        self._revise = revise
        self._raises = raises

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        self.initial_calls += 1
        return ExecutionPlan(
            name="two-node-chain",
            goal=goal,
            tasks=(
                PlanTaskSpec(key="research", role="researcher"),
                PlanTaskSpec(key="write", role="writer", requires=("research",)),
            ),
        )

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal, current_plan, feedback, node_facts
        assert decision is not None
        self.requests.append(decision)
        if self._raises is not None:
            raise self._raises
        if self._revise is not None:
            return self._revise
        return PlanDelta(rationale="all tasks done", complete=True, result_nodes=("write",))


# ---- triggers (D5) ------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_node_chain_runs_with_one_orchestrator_revise_call() -> None:
    # Edges are ordering the orchestrator already decided: the second node runs
    # without a decision; the orchestrator is invoked once, on the empty ready set.
    service = goal_session_service()
    planner = CountingPlanner()
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    assert session.status is SessionStatus.COMPLETED
    assert planner.initial_calls == 1
    assert [request.trigger for request in planner.requests] == [
        OrchestratorDecisionTrigger.READY_SET_EMPTY
    ]
    assert [(fact.round, fact.kind) for fact in session.decisions] == [
        (1, OrchestratorDecisionKind.PLAN),
        (2, OrchestratorDecisionKind.COMPLETE),
    ]
    assert session.decision_rounds_used == 2


@pytest.mark.asyncio
async def test_empty_delta_on_empty_ready_set_is_not_completion() -> None:
    service = goal_session_service()
    planner = CountingPlanner(revise=PlanDelta(rationale="nothing to change"))
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        max_decision_rounds=3,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    # Each no-change round is admitted as a fact; none completes the session,
    # and the budget ends it in FAILED rather than a silent completion.
    assert [fact.kind for fact in session.decisions] == [
        OrchestratorDecisionKind.PLAN,
        OrchestratorDecisionKind.NO_CHANGE,
        OrchestratorDecisionKind.NO_CHANGE,
    ]
    assert session.status is SessionStatus.FAILED
    assert session.committed_session_transition is None
    assert "decision budget exhausted" in (session.error_message or "")


@pytest.mark.asyncio
async def test_decision_trigger_maps_only_d5_moments() -> None:
    # The trigger reads Control's route row (ADR-0015 D2); it never re-derives it.
    _control, session_id, delivery = await _autonomous_session_with_decision()
    _control, _sid, unverifiable = await _autonomous_session_with_decision(
        status=CheckStatus.UNVERIFIABLE
    )
    _control, _sid, declared = await _session_with_decision("missing report")

    assert delivery.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    assert decision_trigger(delivery) is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
    # R2: an unverifiable check goes to a human, never to the orchestrator.
    assert unverifiable.gate_route is GateRoute.UNVERIFIABLE
    assert decision_trigger(unverifiable) is None
    # R4: a declared session's delivery failure goes to a human.
    assert declared.gate_route is GateRoute.DELIVERY_FAILED_DECLARED
    assert decision_trigger(declared) is None
    # A forged decision without Control's row is not a trigger.
    assert decision_trigger(_awaiting_gate(session_id, delivery.gate)) is None
    assert decision_trigger(_decision(session_id, RuntimeDecisionKind.READY_SET_EMPTY)) is (
        OrchestratorDecisionTrigger.READY_SET_EMPTY
    )
    assert decision_trigger(_decision(session_id, RuntimeDecisionKind.CONTINUE)) is (
        OrchestratorDecisionTrigger.BUDGET_NEAR
    )
    assert decision_trigger(_decision(session_id, RuntimeDecisionKind.COMPLETE)) is None
    assert decision_trigger(_decision(session_id, RuntimeDecisionKind.FAIL)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "proof_status", [VerifierProofStatus.NOT_PROVEN, VerifierProofStatus.FAILED]
)
async def test_contract_provenance_is_gate_mechanics_not_a_delivery_trigger(
    proof_status: VerifierProofStatus,
) -> None:
    # Provenance binds evidence to the declared contract inside the Gate; the
    # builtin evaluator reports it unverifiable, a stop for a human (R2), never
    # an orchestrator resolution.
    _control, _session_id, decision = await _autonomous_session_with_decision(
        evaluator_ref="task_contract.provenance",
        evaluator_profile_ref=PROVENANCE_PROFILE_REF,
        proof_status=proof_status,
        builtin_verifier_gate=True,
    )

    assert decision.gate is not None
    assert decision.gate.halting_fact.status is CheckStatus.UNVERIFIABLE
    assert decision.gate_route is GateRoute.UNVERIFIABLE
    assert decision_trigger(decision) is None


@pytest.mark.asyncio
async def test_unverifiable_check_is_not_an_orchestrator_resolution() -> None:
    control, session_id, gate = await _autonomous_session_with_gate(
        status=CheckStatus.UNVERIFIABLE
    )
    session = await control.reserve_decision_round(session_id)
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(
        DecisionRefusedError, match="route unverifiable allows orchestrator no decision"
    ):
        await control.consume_orchestrator_decision(
            session_id,
            _resolution(session, gate, NodeResolution.ACCEPT),
        )

    stored = await control.service.get_session(session_id)
    assert stored.model_dump(mode="json") == before
    assert stored.status is SessionStatus.WAITING_GATE
    assert all(fact.gate_id != gate.id for fact in stored.decisions)


# ---- route table (ADR-0015 D2) --------------------------------------------------


class _StubSessionAgent:
    """Returns one committed Control decision, as a node run would."""

    def __init__(self, decision: RuntimeDecision) -> None:
        self.decision = decision

    async def run_session(self, session_id: str, **_kwargs: object) -> RuntimeDecision:
        return self.decision


async def _run_decision_loop(control: ControlPlane, decision: RuntimeDecision) -> CountingPlanner:
    planner = CountingPlanner()
    agent = _StubSessionAgent(decision)

    async def agent_for_session(_session_id: str) -> _StubSessionAgent:
        return agent

    runtime = goal_repair_runtime.GoalDecisionRuntime(
        control=control,
        planner=planner,
        session_state=GoalSessionState(control),
        agent_for_session=agent_for_session,  # type: ignore[arg-type]
        validate_candidate=lambda _plan: None,
    )
    returned = await runtime.run(decision.session_id)
    assert returned == decision
    return planner


@pytest.mark.asyncio
async def test_legality_and_delivery_failure_fails_and_admits_no_decision() -> None:
    # Negative 2 / R1: legality wins over delivery; FAILED is not overridable.
    control, session_id, decision = await _autonomous_session_with_decision(
        registry=_legality_and_delivery_failed_registry()
    )
    stored = await control.service.get_session(session_id)
    facts = {
        (fact.category.value, fact.status.value)
        for fact in stored.nodes["work"].latest_attempt().committed_gate_result.evaluator_results
    }

    assert facts == {("legality", "failed"), ("delivery", "failed")}
    assert decision.kind is RuntimeDecisionKind.FAIL
    assert stored.status is SessionStatus.FAILED
    assert stored.nodes["work"].gates == []
    planner = await _run_decision_loop(control, decision)
    assert planner.requests == []
    with pytest.raises(DecisionRefusedError, match="cannot reserve"):
        await control.reserve_decision_round(session_id)
    # R1 records no stop: a decision naming its result is refused, not applied.
    with pytest.raises(DecisionRefusedError, match="unknown gate"):
        await control.submit_decision(
            session_id,
            HumanDecision(
                gate_id=stored.nodes["work"].latest_attempt().committed_gate_result.id,
                resolution=NodeResolution.ACCEPT,
                accepted_checks=("failed_verifier",),
                actor="operator",
            ),
        )
    assert (await control.service.get_session(session_id)).status is SessionStatus.FAILED


@pytest.mark.asyncio
async def test_unverifiable_with_delivery_failure_goes_to_human_without_orchestrator() -> None:
    # Negative 3 / R2 above R3.
    registry = GateRegistry(
        [
            FixedFactEvaluator(
                GateContract(ref="test.unverifiable"),
                CheckStatus.UNVERIFIABLE,
                reason_code="proof_unavailable",
            ),
            _FailedVerifierEvaluator(),
        ],
        profile_ref="test.unverifiable-and-failed",
    )
    control, session_id, decision = await _autonomous_session_with_decision(registry=registry)

    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate is not None
    assert {(fact.category.value, fact.status.value) for fact in decision.gate.result.evaluator_results} == {
        ("delivery", "unverifiable"),
        ("delivery", "failed"),
    }
    assert decision.gate_route is GateRoute.UNVERIFIABLE
    planner = await _run_decision_loop(control, decision)
    assert planner.requests == []
    stored = await control.service.get_session(session_id)
    assert stored.status is SessionStatus.WAITING_GATE
    assert stored.decision_rounds_used == 1


@pytest.mark.asyncio
async def test_unverifiable_stop_refuses_human_approve_with_zero_writes() -> None:
    # Q1: R2 allows redo / fail only, also for a human.
    control, session_id, gate = await _autonomous_session_with_gate(
        status=CheckStatus.UNVERIFIABLE
    )
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    for accepted in ((), ("failed_verifier",)):
        with pytest.raises(DecisionRefusedError, match="not accept"):
            await control.submit_decision(
                session_id,
                HumanDecision(
                    gate_id=gate.id,
                    resolution=NodeResolution.ACCEPT,
                    accepted_checks=accepted,
                    actor="operator",
                ),
            )
    assert (await control.service.get_session(session_id)).model_dump(mode="json") == before

    await control.submit_decision(
        session_id,
        HumanDecision(gate_id=gate.id, resolution=NodeResolution.FAIL_SESSION, actor="operator"),
    )
    assert (await control.service.get_session(session_id)).status is SessionStatus.FAILED


@pytest.mark.asyncio
async def test_autonomous_schema_failure_routes_to_orchestrator() -> None:
    # Negative 4 (behavior change, Q4): a schema failure is a delivery fact, so
    # an autonomous session hands it to the orchestrator (R3), not a human.
    class _Schema(BaseModel):
        title: str

    registry = GateRegistry(
        [SchemaCheckEvaluator(GateContract(ref="test.schema"), _Schema), VerifierFeedbackEvaluator()],
        profile_ref="test.schema-profile",
    )
    _control, _session_id, decision = await _autonomous_session_with_decision(registry=registry, proof_status=VerifierProofStatus.PROVEN)

    assert decision.gate is not None
    assert decision.gate.halting_fact.reason_code == "schema_validation_failed"
    assert decision.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    assert decision_trigger(decision) is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resolution", "accepted_checks", "error"),
    [
        (NodeResolution.ACCEPT, (), "exactly the failed delivery checks"),
        (NodeResolution.ACCEPT, ("execution_integrity",), "exactly the failed delivery checks"),
        (NodeResolution.ACCEPT, ("not_a_check",), "exactly the failed delivery checks"),
        (
            NodeResolution.ACCEPT,
            ("failed_verifier", "failed_verifier"),
            "exactly the failed delivery checks",
        ),
        (
            NodeResolution.ACCEPT,
            ("failed_verifier", "execution_integrity"),
            "exactly the failed delivery checks",
        ),
        (NodeResolution.REDO, ("failed_verifier",), "only an accept names"),
    ],
)
async def test_accept_must_name_exactly_the_failed_checks_or_is_refused(
    resolution: NodeResolution,
    accepted_checks: tuple[str, ...],
    error: str,
) -> None:
    # Negative 5: a refused accept writes nothing and its round stays consumed.
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(DecisionRefusedError, match=error):
        await control.consume_orchestrator_decision(
            session_id,
            _resolution(session, gate, resolution, accepted_checks=accepted_checks),
        )

    stored = await control.service.get_session(session_id)
    assert stored.model_dump(mode="json") == before
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.decisions] == [1]


@pytest.mark.asyncio
async def test_accept_records_the_accepted_checks_in_the_decision_fact() -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)

    await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.ACCEPT)
    )

    stored = await control.service.get_session(session_id)
    fact = stored.decisions[-1]
    assert fact.accepted_checks == ("failed_verifier",)
    # The fact is the only record of the accept; the gate carries no decision.
    assert fact.gate_id == gate.id
    assert fact.route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    assert "decision" not in stored.nodes["work"].gates[0].model_dump()


@pytest.mark.asyncio
async def test_human_accept_of_a_delivery_failure_must_name_the_checks() -> None:
    # Q1: R4 (declared) human accept lists exactly the failed delivery checks.
    control, session_id, gate = await _session_with_gate("missing report")
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    for accepted in ((), ("failed_verifier", "failed_verifier"), ("x",)):
        with pytest.raises(DecisionRefusedError, match="exactly the failed delivery checks"):
            await control.submit_decision(
                session_id,
                HumanDecision(
                    gate_id=gate.id,
                    resolution=NodeResolution.ACCEPT,
                    accepted_checks=accepted,
                    actor="operator",
                ),
            )
    assert (await control.service.get_session(session_id)).model_dump(mode="json") == before

    await control.submit_decision(
        session_id,
        HumanDecision(
            gate_id=gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=("failed_verifier",),
            actor="operator",
        ),
    )
    stored = await control.service.get_session(session_id)
    assert stored.nodes["work"].status is NodeStatus.COMPLETED
    # G2: the human accept is a decision fact with the human as actor.
    [fact] = stored.decisions
    assert (fact.actor_kind, fact.actor, fact.round) == (DecisionActorKind.HUMAN, "operator", None)
    assert fact.accepted_checks == ("failed_verifier",)


@pytest.mark.asyncio
async def test_candidate_validator_defect_propagates_without_consuming_a_refusal() -> None:
    # C3: only typed admission refusals count as a refused round.
    control, session_id, gate = await _autonomous_session_with_gate()
    planner = CountingPlanner(
        revise=PlanDelta(
            rationale="redo with a change",
            resolution=NodeResolution.REDO,
            update_tasks=(PlanTaskSpec(key="work", role="writer", description="again"),),
        )
    )
    session = await control.service.get_session(session_id)

    def broken_validator(_plan: ExecutionPlan) -> None:
        raise ValueError("validator defect")

    runtime = goal_repair_runtime.GoalDecisionRuntime(
        control=control,
        planner=planner,
        session_state=GoalSessionState(control),
        agent_for_session=None,  # type: ignore[arg-type]
        validate_candidate=broken_validator,
    )
    plan = ExecutionPlan(
        name="goal-decision-runtime",
        goal=GoalSpec(objective="repair work"),
        tasks=(PlanTaskSpec(key="work", role="writer"),),
    )
    runtime._session_state.plan_from_session = lambda _session: plan  # type: ignore[method-assign]

    with pytest.raises(ValueError, match="validator defect"):
        await runtime.decide(session_id, OrchestratorDecisionTrigger.ACCEPTANCE_FAILED, gate=gate)

    stored = await control.service.get_session(session_id)
    # The round was reserved before the invocation, but no refusal looped.
    assert len(planner.requests) == 1
    assert stored.decision_rounds_used == session.decision_rounds_used + 1
    assert [fact.round for fact in stored.decisions] == [1]


@pytest.mark.asyncio
async def test_only_a_typed_completion_refusal_is_a_refused_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # C3: completion that the committed facts cannot support is refused;
    # any other error while building the proposal is a defect and propagates.
    control, session_id, _gate = await _autonomous_session_with_gate()
    session = await control.service.get_session(session_id)
    runtime = goal_repair_runtime.GoalDecisionRuntime(
        control=control,
        planner=CountingPlanner(),
        session_state=GoalSessionState(control),
        agent_for_session=None,  # type: ignore[arg-type]
        validate_candidate=lambda _plan: None,
    )
    request = DecisionRequest(
        trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY, round=2, rounds_remaining=2
    )
    complete = PlanDelta(rationale="done", complete=True, result_nodes=("work",))

    with pytest.raises(DecisionRefusedError, match="lacks committed transition"):
        runtime._decision(session, request, complete, None)

    def defect(_session: RuntimeSession, _result_nodes: tuple[str, ...]) -> object:
        raise RuntimeError("completion defect")

    monkeypatch.setattr(OrchestratorAgent, "session_completion_proposal", defect)
    with pytest.raises(RuntimeError, match="completion defect"):
        runtime._decision(session, request, complete, None)


# ---- typed resolution (D6) ----------------------------------------------------


@pytest.mark.asyncio
async def test_accept_resolution_completes_node_without_requeue() -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)

    result = await control.consume_orchestrator_decision(
        session_id,
        _resolution(session, gate, NodeResolution.ACCEPT),
    )

    stored = await control.service.get_session(session_id)
    work = stored.nodes["work"]
    assert result.kind is RuntimeDecisionKind.CONTINUE
    assert work.status is NodeStatus.COMPLETED
    assert len(work.attempts) == 1
    fact = stored.decisions[-1]
    assert (fact.actor_kind, fact.actor) == (DecisionActorKind.ORCHESTRATOR, "orchestrator")
    assert fact.resolution is NodeResolution.ACCEPT
    assert fact.trigger is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
    assert fact.gate_id == gate.id
    assert fact.node_key == "work"
    authorization = work.latest_attempt().transition_authorizations[-1]
    assert authorization.source.value == "decision"
    assert authorization.decision_id == fact.id


@pytest.mark.asyncio
async def test_redo_and_fail_session_resolutions_are_applied_as_given() -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.REDO)
    )
    redone = await control.service.get_session(session_id)
    assert redone.nodes["work"].status is NodeStatus.QUEUED
    assert redone.decisions[-1].resolution is NodeResolution.REDO
    assert redone.decisions[-1].gate_id == gate.id

    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    result = await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.FAIL_SESSION)
    )
    failed = await control.service.get_session(session_id)
    assert result.kind is RuntimeDecisionKind.FAIL
    assert failed.status is SessionStatus.FAILED
    assert failed.decisions[-1].resolution is NodeResolution.FAIL_SESSION
    assert failed.decisions[-1].gate_id == gate.id


@pytest.mark.asyncio
async def test_replace_resolution_removes_failed_node_in_one_write() -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    revision = GoalWorkflowProposal(
        goal=dict(session.goal or {}),
        blueprint=WorkflowBlueprint(
            name=session.workflow_blueprint.name,
            nodes=(WorkflowNodeSpec(key="next", role="writer"),),
        ),
    )

    await control.consume_orchestrator_decision(
        session_id,
        _resolution(session, gate, NodeResolution.REPLACE, revision=revision),
    )

    stored = await control.service.get_session(session_id)
    assert [node.key for node in stored.workflow_blueprint.nodes] == ["next"]
    assert stored.nodes["work"].status is NodeStatus.STALE
    fact = stored.decisions[-1]
    assert fact.kind is OrchestratorDecisionKind.REVISE
    assert fact.base_workflow_digest == session.workflow_digest
    assert fact.result_workflow_digest == stored.workflow_digest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resolution", "error"),
    [
        (None, "requires a resolution"),
        (NodeResolution.REPLACE, "replace requires a plan change"),
    ],
)
async def test_missing_or_malformed_resolution_is_refused_with_zero_writes(
    resolution: NodeResolution | None,
    error: str,
) -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(DecisionRefusedError, match=error):
        await control.consume_orchestrator_decision(
            session_id, _resolution(session, gate, resolution)
        )

    stored = await control.service.get_session(session_id)
    assert stored.model_dump(mode="json") == before
    # The refused round stays consumed: it was reserved before invocation.
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.decisions] == [1]


@pytest.mark.asyncio
async def test_refused_decision_round_emits_failed_planning_event_and_counts() -> None:
    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner = CountingPlanner(
        revise=PlanDelta(rationale="bad", resolution=NodeResolution.ACCEPT)
    )
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        emitter=Emitter([observer]),
        max_decision_rounds=2,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    failed = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    completed = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED
    ]
    assert session.status is SessionStatus.FAILED
    assert [(event.detail["trigger"], event.detail["round"]) for event in failed] == [
        ("ready_set_empty", 2)
    ]
    assert failed[0].detail["error_type"] == "DecisionRefusedError"
    assert [(event.detail["trigger"], event.detail["round"]) for event in completed] == [
        ("initial", 1)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["planner", "replan_facts"])
async def test_planning_defect_propagates_without_refusal_or_extra_round(
    site: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A plain ValueError from planning or fact-assembly code is a defect, not an
    # orchestrator refusal: it is raised, not looped as a refused round.
    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner = CountingPlanner(
        raises=ValueError("planning defect") if site == "planner" else None
    )
    if site == "replan_facts":

        def broken_facts(session: RuntimeSession) -> tuple[ReplanNodeFacts, ...]:
            raise ValueError("planning defect")

        monkeypatch.setattr(goal_repair_runtime, "returned_node_facts", broken_facts)
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        emitter=Emitter([observer]),
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )
    session = await agent.start_goal(GoalSpec(objective="Research then write"))

    with pytest.raises(ValueError, match="planning defect") as raised:
        await agent.run_goal_session(session.id)

    stored = await service.get_session(session.id)
    assert not isinstance(raised.value, DecisionRefusedError)
    # Only the round reserved before the invocation (D7); no further round.
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.decisions] == [1]
    assert not [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]


@pytest.mark.asyncio
async def test_unparseable_orchestrator_output_is_a_refused_round() -> None:
    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner = CountingPlanner(raises=PlannerOutputError("not a plan delta"))
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        emitter=Emitter([observer]),
        max_decision_rounds=3,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    refused = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    assert [event.detail["round"] for event in refused] == [2, 3]
    assert session.status is SessionStatus.FAILED
    assert "decision budget exhausted" in (session.error_message or "")


class _ModelReviseCountingPlanner(ModelGoalPlanner):
    """Real model revise path over a fixed initial plan (C2 negative cases)."""

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        return await CountingPlanner().initial_plan(goal)


def _model_revise_agent(
    service: SessionService, planner_provider: MockProvider, observer: ListObserver
) -> GoalDrivenOrchestratorAgent:
    return GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=_ModelReviseCountingPlanner(planner_provider),
        emitter=Emitter([observer]),
        max_decision_rounds=3,
        decision_rounds_threshold=0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["diagnostics", "invocation"])
async def test_planner_bookkeeping_defect_propagates_without_repair_call(
    site: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # C2 negative 10 (ADR-0015 D6): a ValueError from diagnostics/invocation
    # bookkeeping on a well-formed delta is a defect, never malformed output.
    def broken(*args: object, **kwargs: object) -> object:
        raise ValueError("bookkeeping defect")

    if site == "diagnostics":
        monkeypatch.setattr(planning_diagnostics, "with_delta_diagnostics", broken)
    else:
        monkeypatch.setattr(ModelGoalPlanner, "_with_invocation", broken)
    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner_provider = MockProvider(
        scripted=[ScriptedTurn(content='{"rationale": "all done", "complete": true}')]
    )
    agent = _model_revise_agent(service, planner_provider, observer)
    session = await agent.start_goal(GoalSpec(objective="Research then write"))

    with pytest.raises(ValueError, match="bookkeeping defect") as raised:
        await agent.run_goal_session(session.id)

    stored = await service.get_session(session.id)
    assert not isinstance(raised.value, PlannerOutputError | DecisionRefusedError)
    assert len(planner_provider.invocations) == 1
    # Only the round reserved before the invocation (D7); no refused round.
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.decisions] == [1]
    assert not [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]


_UNKNOWN_TASK_DELTA = '{"rationale": "drop", "remove_task_keys": ["missing"]}'
_INVALID_FIELD_DELTA = '{"rationale": "accept", "resolution": "shrug"}'
_INVALID_SPEC_DELTA = json.dumps(
    {
        "rationale": "add reviewer",
        "add_tasks": [
            {
                "key": "review",
                "role": "reviewer",
                "execution_mode": "direct",
                "agent": {"id": "reviewer", "role": "reviewer", "tools": ["web.search"]},
            }
        ],
    }
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("I would drop the report.", "non-JSON"),
        ('I would start by...\n{"rationale": "all done", "complete": true}', "non-JSON"),
        (_UNKNOWN_TASK_DELTA, "cannot remove unknown task"),
        (_INVALID_FIELD_DELTA, "resolution must be one of"),
        (_INVALID_SPEC_DELTA, "declares tools but task allows no tools"),
    ],
    ids=["prose", "prose-wrapped-json", "unknown-task", "invalid-field", "pydantic-validation"],
)
async def test_malformed_orchestrator_output_is_one_call_and_a_refused_round(
    output: str, reason: str
) -> None:
    # PLAN-20261002-001 WP2b (ADR-0014 D4/D7): one decision round is one model
    # call; malformed or inadmissible output is refused with zero writes and its
    # reserved round stays consumed. Nothing repairs it inside the round.
    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner_provider = MockProvider(scripted=[ScriptedTurn(content=output)] * 4)
    agent = _model_revise_agent(service, planner_provider, observer)
    started = await agent.start_goal(GoalSpec(objective="Research then write"))

    await agent.run_goal_session(started.id)

    refused = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    assert [event.detail["round"] for event in refused] == [2, 3]
    assert all(event.detail["error_type"] == "DecisionRefusedError" for event in refused)
    assert all(reason in str(event.detail) for event in refused)
    # Exactly one call per refused round: rounds 2 and 3, no repair call.
    assert len(planner_provider.invocations) == 2
    stored = await service.get_session(started.id)
    assert stored.decision_rounds_used == 3
    assert [fact.round for fact in stored.decisions] == [1]
    assert stored.workflow_blueprint == started.workflow_blueprint
    assert stored.status is SessionStatus.FAILED
    assert "decision budget exhausted" in (stored.error_message or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("retryable", [True, False])
async def test_provider_failure_in_a_revise_round_propagates_and_is_not_a_refusal(
    retryable: bool,
) -> None:
    # PLAN-20261002-001 WP2b + Q8: no in-call retry; the error reaches the
    # caller, the reserved round stays consumed, nothing else is written, and no
    # ORCHESTRATOR_PLANNING_FAILED is emitted (a runtime error is not a refusal).
    error = ProviderInvocationError(
        ProviderFailure(
            provider="synthetic",
            kind=ProviderFailureKind.TRANSPORT,
            safe_message="synthetic transport",
            retryable=retryable,
        )
    )

    class FailingProvider(MockProvider):
        calls = 0

        async def complete(self, *args: object, **kwargs: object) -> Any:
            self.calls += 1
            raise error

    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner_provider = FailingProvider()
    agent = _model_revise_agent(service, planner_provider, observer)
    started = await agent.start_goal(GoalSpec(objective="Research then write"))

    with pytest.raises(ProviderInvocationError) as raised:
        await agent.run_goal_session(started.id)

    assert raised.value is error
    assert planner_provider.calls == 1
    stored = await service.get_session(started.id)
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.decisions] == [1]
    assert stored.workflow_blueprint == started.workflow_blueprint
    assert not [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]


def _initial_plan_agent(
    store: InMemorySessionStore, provider: MockProvider, observer: ListObserver
) -> GoalDrivenOrchestratorAgent:
    service = goal_session_service(store, emitter=Emitter([observer]))
    return GoalDrivenOrchestratorAgent(
        provider=provider,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=ModelGoalPlanner(provider),
        emitter=Emitter([observer]),
        max_decision_rounds=3,
        decision_rounds_threshold=0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        "not JSON",
        'I would start by...\n{"tasks": [{"key": "w", "role": "r", "execution_mode": "direct"}]}',
        '{"tasks": []}',
    ],
    ids=["prose", "prose-wrapped-json", "inadmissible"],
)
async def test_refused_initial_plan_is_one_call_and_writes_no_session(output: str) -> None:
    # PLAN-20261002-001 WP2b: no session exists to consume a round, so a
    # refused initial plan is a typed zero-write refusal from start_goal.
    observer = ListObserver()
    store = InMemorySessionStore()
    provider = MockProvider(scripted=[ScriptedTurn(content=output)] * 2)
    agent = _initial_plan_agent(store, provider, observer)

    with pytest.raises(PlannerOutputError):
        await agent.start_goal(GoalSpec(objective="Research then write"))

    assert await store.all_ids() == []
    assert len(provider.invocations) == 1
    failed = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    assert [(event.detail["round"], event.detail["error_type"]) for event in failed] == [
        (1, "PlannerOutputError")
    ]


@pytest.mark.asyncio
async def test_initial_plan_provider_failure_propagates_without_a_refusal_event() -> None:
    error = ProviderInvocationError(
        ProviderFailure(
            provider="synthetic",
            kind=ProviderFailureKind.TRANSPORT,
            safe_message="synthetic transport",
            retryable=True,
        )
    )

    class FailingProvider(MockProvider):
        calls = 0

        async def complete(self, *args: object, **kwargs: object) -> Any:
            self.calls += 1
            raise error

    observer = ListObserver()
    store = InMemorySessionStore()
    provider = FailingProvider()
    agent = _initial_plan_agent(store, provider, observer)

    with pytest.raises(ProviderInvocationError) as raised:
        await agent.start_goal(GoalSpec(objective="Research then write"))

    assert raised.value is error
    assert provider.calls == 1
    assert await store.all_ids() == []
    assert not [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]


# ---- budget (D7) --------------------------------------------------------------


@pytest.mark.asyncio
async def test_decision_budget_is_durable_and_exhaustion_fails_session() -> None:
    store = InMemorySessionStore()
    control, session_id, _gate = await _autonomous_session_with_gate(
        store=store, max_decision_rounds=2
    )

    reserved = await control.reserve_decision_round(session_id)
    assert reserved.decision_rounds_used == 2
    assert reserved.decision_rounds_remaining == 0

    # A fresh Control over the same store (worker restart) sees the durable
    # count; exhaustion is FAILED with a reason, never a gate wait or complete.
    fresh = ControlPlane(SessionService(store))
    exhausted = await fresh.reserve_decision_round(session_id)
    assert exhausted.status is SessionStatus.FAILED
    assert exhausted.error_message == "orchestrator decision budget exhausted: 2 rounds used"
    assert exhausted.committed_session_transition is None
    assert exhausted.decision_rounds_used == 2


@pytest.mark.asyncio
async def test_declared_session_has_no_decision_rounds() -> None:
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service)
    session = await service.create_session(
        WorkflowBlueprint(
            name="declared",
            nodes=(WorkflowNodeSpec(key="work", role="writer"),),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    await service.mark_session_running(session.id)

    with pytest.raises(DecisionRefusedError, match="declared session"):
        await control.reserve_decision_round(session.id)
    assert (await service.get_session(session.id)).decision_rounds_used == 0


@pytest.mark.asyncio
async def test_declared_session_completes_mechanically_without_orchestrator() -> None:
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        workflow=WorkflowBlueprint(
            name="declared-chain",
            nodes=(
                WorkflowNodeSpec(
                    key="research", role="researcher", gate_policy=BUILTIN_NO_GATE_POLICY
                ),
                WorkflowNodeSpec(
                    key="write",
                    role="writer",
                    requires=("research",),
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert stored.status is SessionStatus.COMPLETED
    assert stored.decisions == []
    assert stored.decision_rounds_used == 0


@pytest.mark.asyncio
async def test_continue_is_returned_only_for_budget_near_not_for_a_stale_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # O14 / ADR-0014 D5(c): a CONTINUE maps to BUDGET_NEAR, so run_session must
    # not hand back a stale CONTINUE after another writer ended the session.
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service, gate_fn=_verifier_gate_fn())
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content='{"research": "done"}')]),
        control=control,
        workflow=WorkflowBlueprint(
            name="declared-chain",
            nodes=(
                WorkflowNodeSpec(key="research", role="researcher", gate_policy=BUILTIN_NO_GATE_POLICY),
                WorkflowNodeSpec(
                    key="write",
                    role="writer",
                    requires=("research",),
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    commit = control.consume_execution_outcome

    async def commit_then_cancel(session_id: str, outcome: ExecutionEpisodeOutcome) -> RuntimeDecision:
        decision = await commit(session_id, outcome)
        assert decision.kind is RuntimeDecisionKind.CONTINUE
        await service.cancel_session(session_id)
        return decision

    monkeypatch.setattr(control, "consume_execution_outcome", commit_then_cancel)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.FAIL
    assert decision_trigger(decision) is None


# ---- mode field (D4) ----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("orchestration", "profile", "error"),
    [
        (None, goal_execution_profile(), "declared explicitly"),
        ("autonomous", goal_execution_profile(), "declared explicitly"),
        (SessionOrchestration.DECLARED, goal_execution_profile(), "does not match"),
        (
            SessionOrchestration.AUTONOMOUS,
            goal_execution_profile().model_copy(
                update={"max_decision_rounds": None, "decision_rounds_threshold": None}
            ),
            "requires max_decision_rounds",
        ),
    ],
)
async def test_goal_session_mode_missing_or_mismatched_is_refused_with_zero_writes(
    orchestration: object,
    profile: EffectiveExecutionProfile,
    error: str,
) -> None:
    store = InMemorySessionStore()
    observer = ListObserver()
    service = SessionService(
        store,
        emitter=Emitter([observer]),
        goal_workflow_admission=lambda _proposal: None,
    )

    with pytest.raises(ValueError, match=error):
        await service.create_goal_session(
            _goal_proposal(),
            orchestration=orchestration,  # type: ignore[arg-type]
            effective_execution_profile=profile,
        )

    assert await store.all_ids() == []
    assert observer.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("orchestration", "profile", "error"),
    [
        (None, None, "declared explicitly"),
        (SessionOrchestration.AUTONOMOUS, None, "does not match"),
        (SessionOrchestration.DECLARED, goal_execution_profile(), "cannot carry"),
    ],
)
async def test_declared_session_mode_missing_or_mismatched_is_refused_with_zero_writes(
    orchestration: object,
    profile: EffectiveExecutionProfile | None,
    error: str,
) -> None:
    store = InMemorySessionStore()
    service = SessionService(store)

    with pytest.raises(ValueError, match=error):
        await service.create_session(
            WorkflowBlueprint(
                name="declared",
                nodes=(WorkflowNodeSpec(key="work", role="writer"),),
            ),
            orchestration=orchestration,  # type: ignore[arg-type]
            effective_execution_profile=profile,
        )

    assert await store.all_ids() == []


@pytest.mark.asyncio
async def test_persisted_session_without_mode_fails_closed() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(
        WorkflowBlueprint(
            name="declared",
            nodes=(WorkflowNodeSpec(key="work", role="writer"),),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    payload = session.model_dump()
    RuntimeSession.model_validate(payload)
    del payload["orchestration"]

    with pytest.raises(ValueError, match="orchestration"):
        RuntimeSession.model_validate(payload)


def test_v1_profile_with_max_auto_repairs_fails_closed() -> None:
    payload = goal_execution_profile().model_dump(mode="json")
    del payload["identity_version"]
    del payload["max_decision_rounds"]
    del payload["decision_rounds_threshold"]
    payload["max_auto_repairs"] = 1

    with pytest.raises(ValueError, match="max_auto_repairs"):
        EffectiveExecutionProfile.model_validate(payload)


def test_synthetic_replan_helper_is_deleted() -> None:
    assert not hasattr(goal_repair_runtime, "repair_decision_for_delta")
    assert not hasattr(goal_repair_runtime, "GoalRepairRuntime")


# ---- replan facts (D3a input, M0 tamper guarantee) ----------------------------


@pytest.mark.asyncio
async def test_replan_feedback_comes_from_gate_facts_only() -> None:
    # G2: no human payload feeds the orchestrator; R3 input is the Gate's facts.
    _control, _session_id, gate = await _session_with_gate("write the missing report")

    assert feedback_for_replan(gate) == (
        "artifact.exists: write the missing report",
        "artifact.exists: verifier proof failed",
    )


@pytest.mark.asyncio
async def test_replan_facts_come_from_durable_team_outcome_not_wire_payload() -> None:
    store = InMemorySessionStore()
    wire = {"aggregation": {"summary": "WIRE CONCLUSION"}, "results": ["raw transcript"]}
    control, session_id, gate = await _session_with_gate(
        "write the missing report", team_turns=3,
        output={"collaboration": wire, "text": "node text"},
        store=store,
    )
    await _seed_team_interaction(store, session_id, gate, summary="DURABLE CONCLUSION", gated_turns=2)
    before = node_facts_for_replan(await control.service.get_session(session_id), gate)
    before_returned = returned_node_facts(await control.service.get_session(session_id))
    _tamper_wire_payload(store, session_id, gate)
    tampered = await control.service.get_session(session_id)
    after = node_facts_for_replan(tampered, gate)

    assert before == after
    assert before_returned == returned_node_facts(tampered) == (before,)
    assert before.node_key == "work"
    assert [
        (item.check_id, item.category, item.status) for item in before.gate_checks
    ] == [
        ("failed_verifier", "delivery", "failed"),
    ]
    assert before.failed_verifiers == ("artifact.exists",)
    assert before.coordinator_summary == "DURABLE CONCLUSION"
    assert [
        [check.status for check in item.gate_checks] for item in before.turn_facts
    ] == [
        ["failed"],
        ["failed"],
        [],
    ]
    assert before.output_summary == '{"text": "node text"}'
    assert "WIRE" not in before.model_dump_json()
    assert "raw transcript" not in before.model_dump_json()
    goal = GoalSpec(objective="team work")
    plan = ExecutionPlan(name="p", goal=goal, tasks=(PlanTaskSpec(key="work", role="writer"),))
    assert render_revise_plan_prompt(
        goal, plan, (), node_facts=(before,)
    ) == render_revise_plan_prompt(goal, plan, (), node_facts=(after,))

    # This is a retained declared TEAM history, whose R4 stop belongs to a
    # human. Wire-cache corruption cannot change its formally admitted result.
    await control.submit_decision(session_id, HumanDecision(
        gate_id=gate.id, resolution=NodeResolution.ACCEPT,
        accepted_checks=("failed_verifier",), actor="operator",
    ))
    stored = await control.service.get_session(session_id)
    assert stored.decisions[-1].resolution is NodeResolution.ACCEPT
    assert stored.decisions[-1].actor_kind is DecisionActorKind.HUMAN
    assert stored.orchestration is SessionOrchestration.DECLARED
    assert stored.nodes["work"].status is NodeStatus.COMPLETED


@pytest.mark.asyncio
async def test_returned_facts_cover_nodes_returned_since_last_decision() -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    assert [item.node_key for item in returned_node_facts(session)] == ["work"]

    await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.ACCEPT)
    )

    assert returned_node_facts(await control.service.get_session(session_id)) == ()


@pytest.mark.asyncio
async def test_replan_facts_are_bounded_and_mark_truncation() -> None:
    store = InMemorySessionStore()
    _control, session_id, gate = await _session_with_gate(
        "too long",
        output={"text": "x" * (NODE_OUTPUT_SUMMARY_MAX_CHARS * 3)},
        store=store, team_turns=MAX_TURN_FACTS + 5,
    )
    await _seed_team_interaction(
        store,
        session_id,
        gate,
        summary="s" * (COORDINATOR_SUMMARY_MAX_CHARS * 3),
        gated_turns=MAX_TURN_FACTS + 4,
    )

    facts = node_facts_for_replan(store._sessions[session_id], gate)

    assert len(facts.output_summary) == NODE_OUTPUT_SUMMARY_MAX_CHARS
    assert facts.output_summary.endswith(TRUNCATION_MARKER) and facts.output_truncated
    assert facts.coordinator_summary is not None
    assert len(facts.coordinator_summary) == COORDINATOR_SUMMARY_MAX_CHARS
    assert facts.coordinator_summary.endswith(TRUNCATION_MARKER)
    assert facts.coordinator_summary_truncated
    assert len(facts.turn_facts) == MAX_TURN_FACTS
    assert facts.turn_facts_omitted == 5
    assert facts.turn_facts[-1].turn_index == MAX_TURN_FACTS + 4


# ---- G2 decision facts (ADR-0015 D3) ---------------------------------------------


@pytest.mark.asyncio
async def test_transition_error_in_apply_is_a_defect_not_a_refused_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Negative 9: only DecisionRefusedError is a refused round; an
    # InvalidTransitionError raised while applying propagates to decide's caller.
    observer = ListObserver()
    control, session_id, gate = await _autonomous_session_with_gate()
    planner = CountingPlanner(
        revise=PlanDelta(
            rationale="accept",
            resolution=NodeResolution.ACCEPT,
            accepted_checks=("failed_verifier",),
        )
    )
    runtime = goal_repair_runtime.GoalDecisionRuntime(
        control=control,
        planner=planner,
        session_state=GoalSessionState(control),
        agent_for_session=None,  # type: ignore[arg-type]
        validate_candidate=lambda _plan: None,
        emitter=Emitter([observer]),
    )
    plan = ExecutionPlan(
        name="goal-decision-runtime",
        goal=GoalSpec(objective="repair work"),
        tasks=(PlanTaskSpec(key="work", role="writer"),),
    )
    runtime._session_state.plan_from_session = lambda _session: plan  # type: ignore[method-assign]

    def defect(*_args: object, **_kwargs: object) -> str:
        raise InvalidTransitionError("injected apply defect")

    monkeypatch.setattr(control.service, "_apply_resolution", defect)
    rounds_before = (await control.service.get_session(session_id)).decision_rounds_used

    with pytest.raises(InvalidTransitionError, match="injected apply defect"):
        await runtime.decide(session_id, OrchestratorDecisionTrigger.ACCEPTANCE_FAILED, gate=gate)

    stored = await control.service.get_session(session_id)
    assert len(planner.requests) == 1
    assert stored.decision_rounds_used == rounds_before + 1
    assert [fact.round for fact in stored.decisions] == [1]
    assert not [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]


@pytest.mark.asyncio
async def test_dangling_decision_authorization_is_refused_with_zero_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Done 2: a DECISION authorization must resolve to its fact in the same put.
    control, session_id, gate = await _session_with_gate("missing report")
    before = (await control.service.get_session(session_id)).model_dump(mode="json")
    original = control.service._authorization_from_decision

    def dangling(session: RuntimeSession, attempt: object, gate: Gate, _decision_id: str) -> object:
        return original(session, attempt, gate, "dec-dangling")  # type: ignore[arg-type]

    monkeypatch.setattr(control.service, "_authorization_from_decision", dangling)
    with pytest.raises(InvalidTransitionError, match="does not resolve to its decision fact"):
        await control.submit_decision(
            session_id,
            HumanDecision(gate_id=gate.id, resolution=NodeResolution.REDO, actor="operator"),
        )
    assert (await control.service.get_session(session_id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_every_decision_authorization_resolves_to_its_fact() -> None:
    # Done 2: every R2-R4 disposition yields DECISION authorizations bound to the
    # same gate result and proposal digest as an existing fact.
    stops: list[tuple[ControlPlane, str, Gate, DecisionActorKind, NodeResolution]] = []
    for resolution in (NodeResolution.REDO, NodeResolution.FAIL_SESSION):
        control, session_id, gate = await _autonomous_session_with_gate(
            status=CheckStatus.UNVERIFIABLE
        )
        stops.append((control, session_id, gate, DecisionActorKind.HUMAN, resolution))
    for resolution in (NodeResolution.REDO, NodeResolution.ACCEPT, NodeResolution.FAIL_SESSION):
        control, session_id, gate = await _session_with_gate("missing report")
        stops.append((control, session_id, gate, DecisionActorKind.HUMAN, resolution))
    for resolution in (NodeResolution.REDO, NodeResolution.ACCEPT, NodeResolution.FAIL_SESSION):
        control, session_id, gate = await _autonomous_session_with_gate()
        stops.append((control, session_id, gate, DecisionActorKind.ORCHESTRATOR, resolution))

    for control, session_id, gate, actor_kind, resolution in stops:
        accepted = ("failed_verifier",) if resolution is NodeResolution.ACCEPT else ()
        if actor_kind is DecisionActorKind.HUMAN:
            await control.submit_decision(
                session_id,
                HumanDecision(
                    gate_id=gate.id,
                    resolution=resolution,
                    accepted_checks=accepted,
                    actor="operator",
                ),
            )
        else:
            session = await control.reserve_decision_round(session_id)
            await control.consume_orchestrator_decision(
                session_id, _resolution(session, gate, resolution, accepted_checks=accepted)
            )
        stored = await control.service.get_session(session_id)
        facts = {fact.id: fact for fact in stored.decisions}
        authorizations = [
            item
            for node in stored.nodes.values()
            for attempt in node.attempts
            for item in attempt.transition_authorizations
            if item.source.value == "decision"
        ]
        assert len(authorizations) == 1, (actor_kind, resolution)
        [authorization] = authorizations
        fact = facts[authorization.decision_id or ""]
        assert (fact.actor_kind, fact.resolution) == (actor_kind, resolution)
        assert fact.gate_id == authorization.gate_result_id == gate.id
        assert fact.proposal_digest == authorization.proposal_digest == gate.result.proposal_digest


# ---- helpers ------------------------------------------------------------------



def _delivery_config(evaluator_ref: str = "artifact.exists", *, team_turns: int | None = None) -> dict[str, Any]:
    config: dict[str, Any] = {"task_contract": TaskContract(
        expected_artifacts=("report.md",),
        verifier_refs=(),
    ).model_dump(mode="json")}
    if team_turns is not None:
        config.update(execution_mode="team", mas_team={
            "id": "historical-declared-team",
            "members": [{"id": f"member-{index}", "role": "writer"} for index in range(team_turns)],
            "protocol": {"orchestration": "declared", "mode": "team", "topology": "broadcast"},
        })
    return config

def _goal_proposal() -> GoalWorkflowProposal:
    registry = _failed_verifier_registry()
    return GoalWorkflowProposal(
        goal={"objective": "repair work"},
        blueprint=WorkflowBlueprint(
            name="goal-decision-runtime",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="writer",
                    gate_policy=_policy_for(registry),
                    config=_delivery_config(),
                ),
            ),
        ),
    )


async def _autonomous_session_with_gate(
    *,
    status: CheckStatus = CheckStatus.FAILED,
    output: dict[str, object] | None = None,
    store: InMemorySessionStore | None = None,
    max_decision_rounds: int = 4,
) -> tuple[ControlPlane, str, Gate]:
    control, session_id, decision = await _autonomous_session_with_decision(
        status=status,
        output=output,
        store=store,
        max_decision_rounds=max_decision_rounds,
    )
    assert decision.gate is not None
    return control, session_id, decision.gate


async def _autonomous_session_with_decision(
    *,
    status: CheckStatus = CheckStatus.FAILED,
    evaluator_ref: str = "artifact.exists",
    evaluator_profile_ref: str = ARTIFACT_PROFILE_REF,
    proof_status: VerifierProofStatus = VerifierProofStatus.FAILED,
    output: dict[str, object] | None = None,
    store: InMemorySessionStore | None = None,
    max_decision_rounds: int = 4,
    builtin_verifier_gate: bool = False,
    registry: GateRegistry | None = None,
    report_error: str | None = None,
) -> tuple[ControlPlane, str, RuntimeDecision]:
    # Admission of the goal plan shape is Orchestration's concern; these tests
    # exercise Control's decision admission, so any proposal is admitted.
    service = SessionService(
        store or InMemorySessionStore(),
        goal_workflow_admission=lambda _proposal: None,
    )
    if registry is None:
        registry = (
            GateRegistry(
                [VerifierFeedbackEvaluator()],
                profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
                profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
            )
            if builtin_verifier_gate
            else _failed_verifier_registry(status)
        )
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    proposal = _goal_proposal()
    proposal = proposal.model_copy(
        update={
            "blueprint": proposal.blueprint.model_copy(
                update={
                    "nodes": (
                        proposal.blueprint.nodes[0].model_copy(
                            update={"gate_policy": _policy_for(registry), "config": _delivery_config(evaluator_ref)}
                        ),
                    )
                }
            )
        }
    )
    session = await service.create_goal_session(
        proposal,
        orchestration=SessionOrchestration.AUTONOMOUS,
        effective_execution_profile=goal_execution_profile().model_copy(
            update={"max_decision_rounds": max_decision_rounds}
        ),
    )
    await service.mark_session_running(session.id)
    decision = await _open_failed_decision(
        control,
        session.id,
        evaluator_ref=evaluator_ref,
        evaluator_profile_ref=evaluator_profile_ref,
        proof_status=proof_status,
        message="write the missing report",
        output=output,
        report_error=report_error,
    )
    return control, session.id, decision


def _resolution(
    session: RuntimeSession,
    gate: Gate,
    resolution: NodeResolution | None,
    *,
    revision: GoalWorkflowProposal | None = None,
    accepted_checks: tuple[str, ...] | None = None,
) -> OrchestratorDecision:
    if accepted_checks is None:
        # A well-formed accept names the failed delivery check it accepts.
        accepted_checks = ("failed_verifier",) if resolution is NodeResolution.ACCEPT else ()
    return OrchestratorDecision(
        round=session.decision_rounds_used,
        trigger=OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
        expected_base_digest=session.workflow_digest,
        delta_digest=_DIGEST,
        gate_id=gate.id,
        resolution=resolution,
        accepted_checks=accepted_checks,
        revision=revision,
    )


def _decision(session_id: str, kind: RuntimeDecisionKind) -> RuntimeDecision:
    return RuntimeDecision(
        kind=kind,
        session_id=session_id,
        node_key="work",
        node_status=NodeStatus.QUEUED,
    )


async def _seed_team_interaction(
    store: InMemorySessionStore, session_id: str, gate: Gate, *, summary: str, gated_turns: int,
) -> None:
    """Load explicit retained declared TEAM facts; this never admits or invokes old work."""

    session = store._sessions[session_id]
    parent = session.nodes["work"].attempts[-1]
    spec = parent.node_spec_snapshot
    assert session.orchestration is SessionOrchestration.DECLARED
    assert spec is not None and spec.config["execution_mode"] == "team"
    team = spec.config["mas_team"]
    members = tuple(member["id"] for member in team["members"])
    assert len(members) == gated_turns + 1
    interaction_id = durable_interaction_id(session_id, "work", parent.assignment_id)
    turns = []
    for index, actor_id in enumerate(members):
        execution_id = f"historical-child-{index}"
        trace_id = f"{parent.trace_id}:historical:{index}"
        child = ExecutionEpisodeOutcome(
            session_id=session_id, node_key="work", execution_id=execution_id, trace_id=trace_id,
            harness_id=parent.harness_id,
            report=AgentReport(node_key="work", agent_id=spec.role, harness_id=parent.harness_id,
                               execution_id=execution_id, trace_id=trace_id, output={"text": f"turn {index}"}),
            proposed_transitions=(ProposedStateTransition(node_key="work", kind=ProposedTransitionKind.COMPLETE),),
        )
        child_gate = (await _failed_verifier_registry().to_gate_fn()(session, session.nodes["work"], child)
                      if index < gated_turns else None)
        turns.append(DurableTurn(
            id=f"turn-{index}", interaction_id=interaction_id, turn_index=index, agent_id=actor_id,
            attempt_id=execution_id, parent_execution_id=parent.id, harness_id=parent.harness_id,
            trace_id=trace_id, gate_policy=spec.gate_policy,
            request_digest=canonical_child_request_digest({
                "role": spec.role, "instructions": "historical declared member", "tools": [], "parent_context": None,
            }),
            admitted_outcome=child if child_gate is not None else None,
            admitted_outcome_digest=child.canonical_digest() if child_gate is not None else None,
            committed_gate_result=child_gate,
            status=TurnStatus.FAILED if child_gate is not None else TurnStatus.PENDING,
        ))
    session.durable_interactions[interaction_id] = DurableInteraction(
        id=interaction_id, session_id=session_id, node_key="work", execution_id=parent.id,
        assignment_id=parent.assignment_id, interaction_kind="team", team_id=team["id"],
        protocol_mode=team["protocol"]["mode"], topology=team["protocol"]["topology"], member_ids=members,
        status=InteractionStatus.FAILED, turns=tuple(turns),
        outcome=DurableProtocolOutcome(coordinator=CoordinatorOutcome(summary=summary)),
    )

def _tamper_wire_payload(store: InMemorySessionStore, session_id: str, gate: Gate) -> None:
    attempt = store._sessions[session_id].nodes[gate.node_key].attempts[-1]
    tampered = {"aggregation": {"summary": "TAMPERED"}, "results": ["forged"]}
    attempt.output["collaboration"] = tampered
    assert attempt.admitted_outcome is not None
    assert attempt.admitted_outcome.canonical_digest() == attempt.admitted_outcome_digest


async def _session_with_decision(message: str) -> tuple[ControlPlane, str, RuntimeDecision]:
    service = SessionService(InMemorySessionStore())
    registry = _failed_verifier_registry()
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    session = await service.create_session(
        WorkflowBlueprint(
            name="goal-repair-runtime",
            nodes=(WorkflowNodeSpec(key="work", role="writer", gate_policy=_policy_for(registry), config=_delivery_config()),),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    decision = await _open_failed_decision(
        control,
        session.id,
        evaluator_ref="artifact.exists",
        evaluator_profile_ref=ARTIFACT_PROFILE_REF,
        message=message,
    )
    return control, session.id, decision


async def _session_with_gate(
    message: str,
    *,
    evaluator_ref: str = "artifact.exists",
    evaluator_profile_ref: str = ARTIFACT_PROFILE_REF,
    proof_status: VerifierProofStatus = VerifierProofStatus.FAILED,
    output: dict[str, object] | None = None,
    store: InMemorySessionStore | None = None,
    team_turns: int | None = None,
) -> tuple[ControlPlane, str, Gate]:
    service = SessionService(store or InMemorySessionStore())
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
                    config=_delivery_config(evaluator_ref, team_turns=team_turns),
                ),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    gate = await _open_failed_gate(
        control,
        session.id,
        evaluator_ref=evaluator_ref,
        evaluator_profile_ref=evaluator_profile_ref,
        proof_status=proof_status,
        message=message,
        output=output,
    )
    return control, session.id, gate


def _verifier_gate_fn():  # type: ignore[no-untyped-def]
    return GateRegistry(
        [VerifierFeedbackEvaluator()],
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()


def _failed_verifier_registry(status: CheckStatus = CheckStatus.FAILED) -> GateRegistry:
    return GateRegistry(
        (_FailedVerifierEvaluator(status),),
        profile_ref="test.goal-repair-profile",
    )


def _legality_and_delivery_failed_registry() -> GateRegistry:
    return GateRegistry(
        (
            FixedFactEvaluator(
                GateContract(ref="test.legality", category=CheckCategory.LEGALITY),
                reason_code="legality_failed",
            ),
            _FailedVerifierEvaluator(),
        ),
        profile_ref="test.legality-and-delivery",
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
    evaluator_profile_ref: str,
    message: str,
    output: dict[str, object] | None = None,
    proof_status: VerifierProofStatus = VerifierProofStatus.FAILED,
) -> Gate:
    decision = await _open_failed_decision(
        control,
        session_id,
        evaluator_ref=evaluator_ref,
        evaluator_profile_ref=evaluator_profile_ref,
        message=message,
        output=output,
        proof_status=proof_status,
    )
    assert decision.gate is not None
    return decision.gate


async def _open_failed_decision(
    control: ControlPlane,
    session_id: str,
    *,
    evaluator_ref: str,
    evaluator_profile_ref: str,
    message: str,
    output: dict[str, object] | None = None,
    proof_status: VerifierProofStatus = VerifierProofStatus.FAILED,
    report_error: str | None = None,
) -> RuntimeDecision:
    execution = await control.open_node_execution(
        session_id,
        "work",
        harness_id="goal-repair-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-goal-repair",
    )
    source = await control.service.get_session(session_id)
    provenance = persisted_contract_provenance(session=source, node_key="work")
    assert provenance is not None and provenance.task_contract is not None
    profile = expected_verifier_profile(evaluator_ref)
    assert profile is not None and profile[0] == evaluator_profile_ref
    verifier = VerifierResult(
        session_id=session_id,
        node_key="work",
        execution_id=execution.id,
        trace_id="trace-goal-repair",
        evaluator_ref=evaluator_ref,
        evaluator_profile_ref=evaluator_profile_ref,
        evaluator_profile_version="1",
        evaluator_profile_digest=profile[2],
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=proof_status,
        artifact_refs=provenance.task_contract.expected_artifacts if evaluator_ref == "artifact.exists" else (),
        evidence_refs=(provenance.task_contract.expected_artifacts
                       if evaluator_ref == "artifact.exists" and proof_status is VerifierProofStatus.PROVEN else ()),
        artifact_evidence=(ArtifactVerificationEvidence(
            present_refs=provenance.task_contract.expected_artifacts if proof_status is VerifierProofStatus.PROVEN else (),
            missing_refs=provenance.task_contract.expected_artifacts if proof_status is not VerifierProofStatus.PROVEN else (),
        ) if evaluator_ref == "artifact.exists" else None),
    )
    proofs = (verifier,)
    if evaluator_ref != "artifact.exists":
        artifact_profile = expected_verifier_profile("artifact.exists")
        assert artifact_profile is not None
        refs = provenance.task_contract.expected_artifacts
        proofs += (verifier.model_copy(update={
            "evaluator_ref": "artifact.exists", "evaluator_profile_ref": artifact_profile[0],
            "evaluator_profile_version": artifact_profile[1], "evaluator_profile_digest": artifact_profile[2],
            "proof_status": VerifierProofStatus.PROVEN, "artifact_refs": refs, "evidence_refs": refs,
            "artifact_evidence": ArtifactVerificationEvidence(present_refs=refs),
        }),)
    report = AgentReport(
        node_key="work",
        agent_id=(await control.service.get_session(session_id)).workflow_blueprint.node_spec("work").role,
        harness_id="goal-repair-test-harness",
        execution_id=execution.id,
        trace_id="trace-goal-repair",
        output=output or {},
        error=report_error,
        verifier_results=proofs,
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
        verifier_evidence=proofs,
        failure=FailureCategory.NONE if report_error is None else FailureCategory.MODEL_ERROR,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="work",
                kind=(
                    ProposedTransitionKind.COMPLETE
                    if report_error is None
                    else ProposedTransitionKind.FAIL
                ),
            ),
        ),
    )
    return await control.consume_execution_outcome(session_id, outcome)


def _awaiting_gate(session_id: str, gate: Gate) -> RuntimeDecision:
    return RuntimeDecision(
        kind=RuntimeDecisionKind.AWAIT_GATE,
        session_id=session_id,
        node_key=gate.node_key,
        node_status=NodeStatus.PENDING_GATE,
        gate=gate,
    )
