"""Orchestrator decision boundary tests (ADR-0014 M1: D3a, D5, D6, D7, D4 mode)."""

from __future__ import annotations

import json

import pytest

import hydramind.orchestration.goal_repair_runtime as goal_repair_runtime
import hydramind.orchestration.planning_diagnostics as planning_diagnostics
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    CheckStatus,
    ControlPlane,
    DecisionAction,
    DurableInteraction,
    DurableProtocolOutcome,
    DurableTurn,
    EffectiveExecutionProfile,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FeedbackRecord,
    Gate,
    GateEvaluatorResult,
    GatePolicyMode,
    GoalWorkflowProposal,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    NodeState,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionKind,
    OrchestratorDecisionRefusedError,
    OrchestratorDecisionTrigger,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.verifier_contracts import ARTIFACT_PROFILE_REF, PROVENANCE_PROFILE_REF
from hydramind.gating import GateContract, GateRegistry, VerifierFeedbackEvaluator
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
from hydramind.orchestration.planning_invocation import PlannerOutputError
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import goal_execution_profile, goal_session_service

_DIGEST = "sha256:" + "d" * 64
_NON_DELIVERY_PROFILE_REF = "test.reviewer-verdict"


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
            category=self.contract.category,
            status=CheckStatus.FAILED,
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
        return PlanDelta(rationale="all tasks done", complete=True)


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
    assert [(fact.round, fact.kind) for fact in session.orchestrator_decisions] == [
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
    assert [fact.kind for fact in session.orchestrator_decisions] == [
        OrchestratorDecisionKind.PLAN,
        OrchestratorDecisionKind.NO_CHANGE,
        OrchestratorDecisionKind.NO_CHANGE,
    ]
    assert session.status is SessionStatus.FAILED
    assert session.committed_session_transition is None
    assert "decision budget exhausted" in (session.error_message or "")


@pytest.mark.asyncio
async def test_decision_trigger_maps_only_d5_moments() -> None:
    _control, session_id, delivery_gate = await _session_with_gate("missing report")
    _control, _sid, review_gate = await _session_with_gate(
        "reviewer disagrees",
        evaluator_profile_ref=_NON_DELIVERY_PROFILE_REF,
    )

    assert decision_trigger(_awaiting_gate(session_id, delivery_gate)) is (
        OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
    )
    # REQUIRES_DECISION without a failed delivery check goes to a human.
    assert decision_trigger(_awaiting_gate(session_id, review_gate)) is None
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
    # Provenance binds evidence to the declared contract inside the Gate; its
    # halt is a safety stop for a human, never an orchestrator resolution.
    _control, session_id, gate = await _session_with_gate(
        "task contract provenance not proven",
        evaluator_ref="task_contract.provenance",
        evaluator_profile_ref=PROVENANCE_PROFILE_REF,
        proof_status=proof_status,
    )

    assert decision_trigger(_awaiting_gate(session_id, gate)) is None


@pytest.mark.asyncio
async def test_requires_decision_without_delivery_failure_goes_to_human() -> None:
    control, session_id, gate = await _autonomous_session_with_gate(
        evaluator_profile_ref=_NON_DELIVERY_PROFILE_REF
    )
    session = await control.reserve_decision_round(session_id)
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(OrchestratorDecisionRefusedError, match="not a delivery check"):
        await control.consume_orchestrator_decision(
            session_id,
            _resolution(session, gate, NodeResolution.ACCEPT),
        )

    stored = await control.service.get_session(session_id)
    assert stored.model_dump(mode="json") == before
    assert stored.status is SessionStatus.WAITING_GATE
    assert stored.nodes["work"].gates[0].decision is None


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
    assert work.gates[0].decision is not None
    assert work.gates[0].decision.action is DecisionAction.APPROVE
    assert work.gates[0].decision.actor == "orchestrator"
    fact = stored.orchestrator_decisions[-1]
    assert fact.resolution is NodeResolution.ACCEPT
    assert fact.trigger is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
    assert fact.gate_decision_id == work.gates[0].decision.id
    assert fact.node_key == "work"


@pytest.mark.asyncio
async def test_redo_and_fail_session_resolutions_are_applied_as_given() -> None:
    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.REDO)
    )
    redone = await control.service.get_session(session_id)
    assert redone.nodes["work"].status is NodeStatus.QUEUED
    assert redone.nodes["work"].gates[0].decision.action is DecisionAction.REVISE

    control, session_id, gate = await _autonomous_session_with_gate()
    session = await control.reserve_decision_round(session_id)
    result = await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.FAIL_SESSION)
    )
    failed = await control.service.get_session(session_id)
    assert result.kind is RuntimeDecisionKind.FAIL
    assert failed.status is SessionStatus.FAILED
    assert failed.nodes["work"].gates[0].decision.action is DecisionAction.REJECT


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
    fact = stored.orchestrator_decisions[-1]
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

    with pytest.raises(OrchestratorDecisionRefusedError, match=error):
        await control.consume_orchestrator_decision(
            session_id, _resolution(session, gate, resolution)
        )

    stored = await control.service.get_session(session_id)
    assert stored.model_dump(mode="json") == before
    # The refused round stays consumed: it was reserved before invocation.
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.orchestrator_decisions] == [1]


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
    assert failed[0].detail["error_type"] == "OrchestratorDecisionRefusedError"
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
    assert not isinstance(raised.value, OrchestratorDecisionRefusedError)
    # Only the round reserved before the invocation (D7); no further round.
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.orchestrator_decisions] == [1]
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
        planner=_ModelReviseCountingPlanner(planner_provider, max_json_repairs=1),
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
    assert not isinstance(raised.value, PlannerOutputError | OrchestratorDecisionRefusedError)
    assert len(planner_provider.invocations) == 1
    # Only the round reserved before the invocation (D7); no refused round.
    assert stored.decision_rounds_used == 2
    assert [fact.round for fact in stored.orchestrator_decisions] == [1]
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
        (_UNKNOWN_TASK_DELTA, "cannot remove unknown task"),
        (_INVALID_FIELD_DELTA, "resolution must be one of"),
        (_INVALID_SPEC_DELTA, "declares tools but task allows no tools"),
    ],
    ids=["unknown-task", "invalid-field", "pydantic-validation"],
)
async def test_malformed_orchestrator_output_is_repaired_then_refused(
    output: str, reason: str
) -> None:
    # C2 negative 11: malformed output still takes the semantic repair pass and
    # then becomes a refused, counted round (M1 semantics kept).
    observer = ListObserver()
    service = goal_session_service(emitter=Emitter([observer]))
    planner_provider = MockProvider(scripted=[ScriptedTurn(content=output)] * 4)
    agent = _model_revise_agent(service, planner_provider, observer)

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    refused = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    assert [event.detail["round"] for event in refused] == [2, 3]
    assert all(event.detail["error_type"] == "OrchestratorDecisionRefusedError" for event in refused)
    assert all(reason in str(event.detail) for event in refused)
    # Each refused round is one invoke plus one semantic repair call.
    assert len(planner_provider.invocations) == 4
    assert session.status is SessionStatus.FAILED
    assert "decision budget exhausted" in (session.error_message or "")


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

    with pytest.raises(OrchestratorDecisionRefusedError, match="declared session"):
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
    assert stored.orchestrator_decisions == []
    assert stored.decision_rounds_used == 0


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
async def test_replan_feedback_comes_from_gate_and_human_payload() -> None:
    _control, _session_id, gate = await _session_with_gate("write the missing report")

    assert feedback_for_replan(gate, {"feedback": "operator requested replan"}) == (
        "operator requested replan",
        "artifact.exists: write the missing report",
        "artifact.exists: verifier proof failed",
    )


@pytest.mark.asyncio
async def test_replan_facts_come_from_durable_team_outcome_not_wire_payload() -> None:
    store = InMemorySessionStore()
    wire = {"aggregation": {"summary": "WIRE CONCLUSION"}, "results": ["raw transcript"]}
    control, session_id, gate = await _autonomous_session_with_gate(
        output={"collaboration": wire, "text": "node text"},
        store=store,
    )
    _seed_team_interaction(store, session_id, gate, summary="DURABLE CONCLUSION", gated_turns=2)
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
        ("execution_integrity", "legality", "passed"),
        ("failed_verifier", "delivery", "failed"),
    ]
    assert before.failed_verifiers == ("artifact.exists",)
    assert before.coordinator_summary == "DURABLE CONCLUSION"
    assert [
        [check.status for check in item.gate_checks] for item in before.turn_facts
    ] == [
        ["passed", "failed"],
        ["passed", "failed"],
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

    # Admission reads only durable Control facts: the tampered bytes change
    # neither the trigger nor whether the orchestrator's decision is admitted.
    session = await control.reserve_decision_round(session_id)
    await control.consume_orchestrator_decision(
        session_id, _resolution(session, gate, NodeResolution.ACCEPT)
    )
    stored = await control.service.get_session(session_id)
    assert stored.orchestrator_decisions[-1].resolution is NodeResolution.ACCEPT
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
        store=store,
    )
    _seed_team_interaction(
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


# ---- helpers ------------------------------------------------------------------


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
                ),
            ),
        ),
    )


async def _autonomous_session_with_gate(
    *,
    evaluator_profile_ref: str = ARTIFACT_PROFILE_REF,
    output: dict[str, object] | None = None,
    store: InMemorySessionStore | None = None,
    max_decision_rounds: int = 4,
) -> tuple[ControlPlane, str, Gate]:
    # Admission of the goal plan shape is Orchestration's concern; these tests
    # exercise Control's decision admission, so any proposal is admitted.
    service = SessionService(
        store or InMemorySessionStore(),
        goal_workflow_admission=lambda _proposal: None,
    )
    control = ControlPlane(service, gate_fn=_failed_verifier_registry().to_gate_fn())
    session = await service.create_goal_session(
        _goal_proposal(),
        orchestration=SessionOrchestration.AUTONOMOUS,
        effective_execution_profile=goal_execution_profile().model_copy(
            update={"max_decision_rounds": max_decision_rounds}
        ),
    )
    await service.mark_session_running(session.id)
    gate = await _open_failed_gate(
        control,
        session.id,
        evaluator_ref="artifact.exists",
        evaluator_profile_ref=evaluator_profile_ref,
        message="write the missing report",
        output=output,
    )
    return control, session.id, gate


def _resolution(
    session: RuntimeSession,
    gate: Gate,
    resolution: NodeResolution | None,
    *,
    revision: GoalWorkflowProposal | None = None,
) -> OrchestratorDecision:
    return OrchestratorDecision(
        round=session.decision_rounds_used,
        trigger=OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
        expected_base_digest=session.workflow_digest,
        delta_digest=_DIGEST,
        gate_id=gate.id,
        resolution=resolution,
        revision=revision,
    )


def _decision(session_id: str, kind: RuntimeDecisionKind) -> RuntimeDecision:
    return RuntimeDecision(
        kind=kind,
        session_id=session_id,
        node_key="work",
        node_status=NodeStatus.QUEUED,
    )


def _seed_team_interaction(
    store: InMemorySessionStore,
    session_id: str,
    gate: Gate,
    *,
    summary: str,
    gated_turns: int,
) -> None:
    """Seed committed team facts as Control would hold them durably."""

    session = store._sessions[session_id]
    interaction_id = durable_interaction_id(session_id, "work")
    turns = tuple(
        DurableTurn(
            id=f"turn-{index}",
            interaction_id=interaction_id,
            turn_index=index,
            agent_id="orchestrator" if index % 2 == 0 else "member",
            committed_gate_result=gate.result if index < gated_turns else None,
        )
        for index in range(gated_turns + 1)
    )
    session.durable_interactions[interaction_id] = DurableInteraction(
        id=interaction_id,
        session_id=session_id,
        node_key="work",
        execution_id=session.nodes["work"].attempts[-1].id,
        turns=turns,
        outcome=DurableProtocolOutcome(coordinator=CoordinatorOutcome(summary=summary)),
    )


def _tamper_wire_payload(store: InMemorySessionStore, session_id: str, gate: Gate) -> None:
    attempt = store._sessions[session_id].nodes[gate.node_key].attempts[-1]
    tampered = {"aggregation": {"summary": "TAMPERED"}, "results": ["forged"]}
    attempt.output["collaboration"] = tampered
    assert attempt.admitted_outcome is not None
    attempt.admitted_outcome.report.output["collaboration"] = tampered


async def _session_with_gate(
    message: str,
    *,
    evaluator_ref: str = "artifact.exists",
    evaluator_profile_ref: str = ARTIFACT_PROFILE_REF,
    proof_status: VerifierProofStatus = VerifierProofStatus.FAILED,
    output: dict[str, object] | None = None,
    store: InMemorySessionStore | None = None,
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
    evaluator_profile_ref: str,
    message: str,
    output: dict[str, object] | None = None,
    proof_status: VerifierProofStatus = VerifierProofStatus.FAILED,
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
        evaluator_profile_ref=evaluator_profile_ref,
        evaluator_profile_version="1",
        evaluator_profile_digest="sha256:" + "1" * 64,
        task_contract_ref="workflow://goal-repair-runtime/work/task-contract",
        task_contract_digest="sha256:" + "2" * 64,
        proof_status=proof_status,
    )
    report = AgentReport(
        node_key="work",
        agent_id="goal-repair-test-agent",
        harness_id="goal-repair-test-harness",
        execution_id=execution.id,
        trace_id="trace-goal-repair",
        output=output or {},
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
