"""ADR-0016: an authorized FAIL in an autonomous session is the orchestrator's
decision point (R5a); a declared session keeps the recipe rule (R5 FAILED)."""

from __future__ import annotations

import pytest

import hydramind.orchestration.goal_agent_factory as goal_agent_factory
from hydramind.control import (
    AgentReport,
    AttemptStatus,
    CheckStatus,
    ControlPlane,
    DecisionRefusedError,
    ExecutionEpisodeOutcome,
    FailureCategory,
    GateRoute,
    HumanDecision,
    InMemorySessionStore,
    NodeResolution,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateContract, GateRegistry
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    OrchestratorAgent,
    PlanDelta,
)
from hydramind.queue import InMemoryQueueAdapter
from hydramind.runtime_worker import QueueExecutionHost, WorkerDeliveryAction
from hydramind.testing import MockProvider, ScriptedTurn
from tests.gate_facts import FixedFactEvaluator
from tests.orchestration.plan001_wp0r_support import (
    NODE_KEY,
    WORKER_A,
)
from tests.orchestration.test_goal_repair_runtime import (
    _DIGEST,
    CountingPlanner,
    _verifier_gate_fn,
)
from tests.orchestration.test_runtime_error_abort import _install_refused_child_adapter

_REASON = "provider returned 500"


class _FailFirstNodeAgent(OrchestratorAgent):
    """Inject one node result at the adapter boundary, then execute normally."""

    failures = 0

    async def _invoke_for_node(self, **kwargs) -> ExecutionEpisodeOutcome:
        if type(self).failures:
            return await super()._invoke_for_node(**kwargs)
        type(self).failures += 1
        from hydramind.orchestration.node_episode import NodeEpisodeBinding
        request = NodeEpisodeBinding(session_id=kwargs.pop("session").id, **kwargs)
        harness_id = self._execution_harness.name
        report = AgentReport(
            node_key=request.node_key, agent_id=request.agent_role,
            harness_id=harness_id, execution_id=request.execution_id,
            trace_id=request.trace_id, lease_token=request.lease_token, error=_REASON,
        )
        return ExecutionEpisodeOutcome(
            session_id=request.session_id, node_key=request.node_key,
            execution_id=request.execution_id, trace_id=request.trace_id,
            harness_id=harness_id, lease_token=request.lease_token, report=report,
            failure=FailureCategory.MODEL_ERROR,
            trace_event_refs=(f"{request.trace_id}:episode:{harness_id}",),
            proposed_transitions=(ProposedStateTransition(
                node_key=request.node_key, kind=ProposedTransitionKind.FAIL, reason=_REASON,
            ),),
        )


class _SequencedPlanner(CountingPlanner):
    def __init__(self, *deltas: PlanDelta) -> None:
        super().__init__()
        self._deltas = list(deltas)

    async def revise_plan(self, *args: object, **kwargs: object) -> PlanDelta:  # type: ignore[override]
        await super().revise_plan(*args, **kwargs)  # type: ignore[arg-type]
        return self._deltas.pop(0)


def _passing_registry() -> GateRegistry:
    return GateRegistry(
        (FixedFactEvaluator(GateContract(ref="test.pass"), CheckStatus.PASSED),),
        profile_ref="test.execution-failure-profile",
    )


async def _r5a_stop():  # type: ignore[no-untyped-def]
    from hydramind.control import (
        ExecutionLeaseMode,
        GoalWorkflowProposal,
        WorkflowBlueprint,
        WorkflowNodeSpec,
    )
    from tests.goal_control import goal_execution_profile
    from tests.orchestration.test_goal_repair_runtime import _policy_for

    # An execution FAIL has no delivery to accept. This fixture declares no
    # artifact proof obligation instead of injecting an unrelated failed proof
    # from the delivery-review fixtures, which would correctly make it R2.
    registry = _passing_registry()
    service = SessionService(InMemorySessionStore(), goal_workflow_admission=lambda _: None)
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    session = await service.create_goal_session(GoalWorkflowProposal(
        goal={"objective": "dispose an actual failed execution"},
        blueprint=WorkflowBlueprint(name="actual-execution-failure", nodes=(WorkflowNodeSpec(
            key="work", role="writer", gate_policy=_policy_for(registry),
        ),)),
    ), orchestration=SessionOrchestration.AUTONOMOUS,
       effective_execution_profile=goal_execution_profile())
    attempt = await control.open_node_execution(session.id, "work", harness_id="failure-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="failure-trace")
    outcome = ExecutionEpisodeOutcome(
        session_id=session.id, node_key="work", execution_id=attempt.id,
        trace_id=attempt.trace_id, harness_id=attempt.harness_id,
        report=AgentReport(node_key="work", agent_id="writer", execution_id=attempt.id,
            trace_id=attempt.trace_id, harness_id=attempt.harness_id, error=_REASON),
        failure=FailureCategory.MODEL_ERROR,
        proposed_transitions=(ProposedStateTransition(node_key="work",
            kind=ProposedTransitionKind.FAIL, reason=_REASON),),
    )
    decision = await control.consume_execution_outcome(session.id, outcome)
    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate_route is GateRoute.EXECUTION_FAILED_AUTONOMOUS
    assert decision.gate is not None
    assert all(check.status is CheckStatus.PASSED for check in decision.gate.result.evaluator_results)
    assert decision.gate.result.subject.outcome_digest == outcome.canonical_digest()
    return control, session.id, decision.gate


def _execution_failed_decision(
    session_rounds: int,
    workflow_digest: str,
    gate_id: str,
    resolution: NodeResolution,
    *,
    trigger: OrchestratorDecisionTrigger = OrchestratorDecisionTrigger.EXECUTION_FAILED,
) -> OrchestratorDecision:
    return OrchestratorDecision(
        round=session_rounds,
        trigger=trigger,
        expected_base_digest=workflow_digest,
        delta_digest=_DIGEST,
        gate_id=gate_id,
        resolution=resolution,
        accepted_checks=("review_check:test.pass",) if resolution is NodeResolution.ACCEPT else (),
    )


@pytest.mark.asyncio
async def test_autonomous_execution_failure_stops_for_the_orchestrator_and_redo_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FailFirstNodeAgent.failures = 0
    monkeypatch.setattr(
        goal_agent_factory,
        "OrchestratorAgent",
        _FailFirstNodeAgent,
    )
    planner = _SequencedPlanner(
        PlanDelta(rationale="run it again", resolution=NodeResolution.REDO),
        PlanDelta(rationale="all tasks done", complete=True, result_nodes=("write",)),
    )
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "done"}'),
                ScriptedTurn(content='{"report": "done"}'),
            ]
        ),
        control=ControlPlane(
            SessionService(
                InMemorySessionStore(),
                goal_workflow_admission=lambda _proposal: None,
            ),
            gate_fn=_verifier_gate_fn(),
        ),
        planner=planner,
        max_decision_rounds=4,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    assert session.status is SessionStatus.COMPLETED
    assert [request.trigger for request in planner.requests] == [
        OrchestratorDecisionTrigger.EXECUTION_FAILED,
        OrchestratorDecisionTrigger.READY_SET_EMPTY,
    ]
    assert planner.requests[0].resolution_required_for == "research"
    redo = session.decisions[1]
    assert (redo.trigger, redo.route, redo.resolution, redo.node_key) == (
        OrchestratorDecisionTrigger.EXECUTION_FAILED,
        GateRoute.EXECUTION_FAILED_AUTONOMOUS,
        NodeResolution.REDO,
        "research",
    )
    # The R5a decision took a round of its own.
    assert [fact.round for fact in session.decisions] == [1, 2, 3]
    assert session.decision_rounds_used == 3
    research = session.nodes["research"]
    assert [attempt.status for attempt in research.attempts] == [
        AttemptStatus.ABORTED,
        AttemptStatus.SUCCEEDED,
    ]
    assert research.status is NodeStatus.COMPLETED
    assert research.gates[0].execution_failed


@pytest.mark.asyncio
async def test_r5a_stop_holds_the_node_without_failing_it() -> None:
    control, session_id, gate = await _r5a_stop()

    stored = await control.service.get_session(session_id)
    assert stored.status is SessionStatus.WAITING_GATE
    assert stored.nodes["work"].status is NodeStatus.PENDING_GATE
    assert gate.execution_failed
    assert gate.halting_fact is None
    assert all(fact.status is CheckStatus.PASSED for fact in gate.result.evaluator_results)


@pytest.mark.asyncio
async def test_fail_session_on_r5a_fails_node_and_session_and_takes_a_round() -> None:
    control, session_id, gate = await _r5a_stop()
    before = await control.service.get_session(session_id)

    session = await control.reserve_decision_round(session_id)
    assert session.decision_rounds_used == before.decision_rounds_used + 1
    await control.consume_orchestrator_decision(
        session_id,
        _execution_failed_decision(
            session.decision_rounds_used,
            session.workflow_digest,
            gate.id,
            NodeResolution.FAIL_SESSION,
        ),
    )

    stored = await control.service.get_session(session_id)
    assert stored.status is SessionStatus.FAILED
    assert stored.nodes["work"].status is NodeStatus.FAILED
    assert stored.decisions[-1].resolution is NodeResolution.FAIL_SESSION
    assert stored.decisions[-1].route is GateRoute.EXECUTION_FAILED_AUTONOMOUS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resolution", "trigger", "message"),
    [
        (NodeResolution.ACCEPT, OrchestratorDecisionTrigger.EXECUTION_FAILED, "not accept"),
        (
            NodeResolution.REDO,
            OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
            "does not answer route",
        ),
    ],
)
async def test_r5a_refuses_accept_and_a_mismatched_trigger_with_zero_writes(
    resolution: NodeResolution,
    trigger: OrchestratorDecisionTrigger,
    message: str,
) -> None:
    control, session_id, gate = await _r5a_stop()
    session = await control.reserve_decision_round(session_id)
    reserved = session.model_dump(mode="json")

    with pytest.raises(DecisionRefusedError, match=message):
        await control.consume_orchestrator_decision(
            session_id,
            _execution_failed_decision(
                session.decision_rounds_used,
                session.workflow_digest,
                gate.id,
                resolution,
                trigger=trigger,
            ),
        )

    after = await control.service.get_session(session_id)
    assert after.model_dump(mode="json") == reserved
    assert after.nodes["work"].status is NodeStatus.PENDING_GATE


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", list(NodeResolution))
async def test_r5a_admits_no_human_decision(resolution: NodeResolution) -> None:
    control, session_id, gate = await _r5a_stop()
    before = (await control.service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(DecisionRefusedError, match="no decision"):
        await control.submit_decision(
            session_id,
            HumanDecision(gate_id=gate.id, resolution=resolution, actor="operator"),
        )

    assert (await control.service.get_session(session_id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_retired_child_adapter_does_not_intercept_actual_subagent_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_refused_child_adapter(monkeypatch)
    from hydramind.control import (
        BUILTIN_NO_GATE_POLICY,
        GoalWorkflowProposal,
        WorkflowBlueprint,
        WorkflowNodeSpec,
    )
    from tests.goal_control import goal_execution_profile
    from tests.orchestration.plan001_wp0r_support import gate_fn
    workflow = WorkflowBlueprint(name="single-child-r5a", nodes=(WorkflowNodeSpec(
        key=NODE_KEY, role=WORKER_A, gate_policy=BUILTIN_NO_GATE_POLICY, config={"execution_mode": "subagent"},
    ),))
    service = SessionService(InMemorySessionStore(), goal_workflow_admission=lambda _: None)
    control = ControlPlane(service, gate_fn=gate_fn())
    session = await service.create_goal_session(
        GoalWorkflowProposal(goal={"objective": "single child failure"}, blueprint=workflow),
        orchestration=SessionOrchestration.AUTONOMOUS,
        effective_execution_profile=goal_execution_profile(),
    )
    agent = OrchestratorAgent(MockProvider(scripted=[ScriptedTurn(content="child attempted")]), control, workflow)
    queue = InMemoryQueueAdapter(max_delivery_attempts=3)
    await queue.enqueue(session.id)
    host = QueueExecutionHost(queue=queue, orchestrator=agent, worker_id="worker-1")

    first = await host.run_once(timeout=0)

    assert first.delivery_action is WorkerDeliveryAction.ACK
    assert first.decision_kind == RuntimeDecisionKind.READY_SET_EMPTY.value
    assert await queue.dead_letters() == ()
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.RUNNING
    node = stored.nodes[NODE_KEY]
    assert node.status is NodeStatus.COMPLETED and node.latest_gate() is None
    assert node.latest_attempt().episode_receipt is not None
    assert stored.durable_interactions == {}
