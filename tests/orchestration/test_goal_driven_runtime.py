"""Goal-driven orchestration path."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    CheckStatus,
    ControlPlane,
    DecisionActorKind,
    GateRoute,
    HumanDecision,
    InMemorySessionStore,
    NodeResolution,
    NodeStatus,
    OrchestratorDecisionTrigger,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    TaskContract,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator
from hydramind.harness import ToolCall
from hydramind.harness.base import StopReason
from hydramind.memory import InMemoryMemoryStore, MemoryScope
from hydramind.orchestration import (
    ExecutionPlan,
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    MemoryContextPolicy,
    MemoryContextQuery,
    NodeExecutionMode,
    OrchestratorAgent,
    PlanDelta,
    PlanTaskSpec,
    PromptLibrary,
    PromptTemplate,
    StoreMemoryContextRetriever,
    TaskContractVerifierRunner,
)
from hydramind.orchestration.goal_repair import DecisionRequest, ReplanNodeFacts
from hydramind.orchestration.planning_contracts import (
    PlannerOutputError,
    recover_goal_execution_plan,
    with_goal_expected_artifacts,
    with_goal_quality_contract,
)
from hydramind.orchestration.planning_payloads import plan_name
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolContext, build_default_tool_registry
from tests.goal_control import (
    GOAL_DECISION_ROUNDS_THRESHOLD,
    GOAL_MAX_DECISION_ROUNDS,
    goal_execution_profile,
    goal_session_service,
    human_review_gate_fn,
)

# Test-supplied decision budget (ADR-0014 D7); src has no default.
BUDGET = {
    "max_decision_rounds": GOAL_MAX_DECISION_ROUNDS,
    "decision_rounds_threshold": GOAL_DECISION_ROUNDS_THRESHOLD,
}


def _verifier_gate_fn():
    return GateRegistry(
        [VerifierFeedbackEvaluator()],
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()


class StubGoalPlanner:
    """A deterministic test-local ``PlannerProvider`` double.

    The rule-based ``StaticGoalPlanner`` was deleted in S96; these tests still
    need a deterministic planner that projects a goal to a single ``work`` task
    (carrying the goal's expected-artifacts/quality-contract) without driving the
    harness. This double implements the ``PlannerProvider`` protocol directly and
    is NOT importable from the package, so it is not a production rule engine.
    """

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        tasks = goal.suggested_tasks or (self._default_task(goal),)
        return with_goal_quality_contract(
            with_goal_expected_artifacts(
                ExecutionPlan(
                    name=plan_name(goal.objective),
                    goal=goal,
                    tasks=tuple(tasks),
                    rationale="stub planner",
                )
            )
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
        del goal, node_facts
        return self._settle(decision, feedback, current_plan)

    @staticmethod
    def _settle(
        decision: DecisionRequest | None,
        feedback: tuple[str, ...],
        current_plan: ExecutionPlan,
    ) -> PlanDelta:
        """Complete on an empty ready set naming the plan's sink tasks as the
        result; fail the session on a failed check."""

        trigger = decision.trigger if decision is not None else None
        complete = trigger is OrchestratorDecisionTrigger.READY_SET_EMPTY
        required = {key for task in current_plan.tasks for key in task.requires}
        return PlanDelta(
            rationale="stub orchestrator does not mutate the plan",
            feedback_refs=feedback,
            complete=complete,
            result_nodes=(
                tuple(task.key for task in current_plan.tasks if task.key not in required)
                if complete
                else ()
            ),
            resolution=(
                NodeResolution.FAIL_SESSION
                if trigger is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
                else None
            ),
        )

    @staticmethod
    def _default_task(goal: GoalSpec) -> PlanTaskSpec:
        team = goal.teams[0] if len(goal.teams) == 1 else None
        agent = goal.agents[0] if team is None and len(goal.agents) == 1 else None
        contract = TaskContract(
            objective=goal.objective,
            acceptance_criteria=goal.success_criteria,
            expected_artifacts=goal.expected_artifacts,
            negative_cases=goal.constraints,
            quality_contract=goal.quality_contract,
        )
        return PlanTaskSpec(
            key="work",
            role="executor",
            description=goal.objective,
            agent=agent,
            team=team,
            contract=contract,
            tools=goal.available_tools,
            execution_mode=(
                NodeExecutionMode.TEAM
                if team is not None
                else NodeExecutionMode.DIRECT
            ),
        )


class RecordingStubPlanner(StubGoalPlanner):
    def __init__(self) -> None:
        self.triggers: list[OrchestratorDecisionTrigger | None] = []

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal, node_facts
        self.triggers.append(decision.trigger if decision is not None else None)
        return self._settle(decision, feedback, current_plan)


class UpdateResearchPlanner(StubGoalPlanner):
    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal
        if decision is None or decision.trigger is not OrchestratorDecisionTrigger.ACCEPTANCE_FAILED:
            return self._settle(decision, feedback, current_plan)
        return PlanDelta(
            update_tasks=(
                PlanTaskSpec(
                    key="research",
                    role="researcher",
                    description="revised research scope",
                ),
            ),
            rationale="revise research task",
            feedback_refs=feedback,
            resolution=NodeResolution.REDO,
        )


class ArtifactRepairPlanner(StubGoalPlanner):
    def __init__(self) -> None:
        self.feedback_seen: tuple[str, ...] = ()

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal
        if decision is None or decision.trigger is not OrchestratorDecisionTrigger.ACCEPTANCE_FAILED:
            return self._settle(decision, feedback, current_plan)
        self.feedback_seen = feedback
        return PlanDelta(
            resolution=NodeResolution.REDO,
            update_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    tools=("artifact.write_text",),
                    contract=TaskContract(
                        expected_artifacts=("reports/done.txt",),
                    ),
                ),
            ),
            rationale="repair missing artifact by enabling artifact writer",
            feedback_refs=feedback,
        )


class RequiredToolRoutingPlanner(StubGoalPlanner):
    def __init__(self) -> None:
        self.feedback_seen: tuple[str, ...] = ()

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        return ExecutionPlan(
            name="required-tool-routing",
            goal=goal,
            tasks=(
                PlanTaskSpec(
                    key="search",
                    role="researcher",
                    description="Call the search tool first.",
                    tools=("search.web",),
                ),
            ),
            rationale="start with search only",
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
        self.feedback_seen = feedback
        # Deterministic routing: when feedback names a missing required tool that
        # is declared available, add a dependent task that calls exactly that tool.
        for item in feedback:
            if "image.generate" in item and "image.generate" in goal.available_tools:
                last_key = (
                    current_plan.tasks[-1].key if current_plan.tasks else None
                )
                return PlanDelta(
                    add_tasks=(
                        PlanTaskSpec(
                            key="use_image_generate",
                            role="executor",
                            description=(
                                "Call required tool image.generate and report "
                                "its result."
                            ),
                            requires=(last_key,) if last_key else (),
                            tools=("image.generate",),
                            contract=TaskContract(
                                objective="Call required tool image.generate.",
                                acceptance_criteria=(
                                    "Tool image.generate has a successful "
                                    "ToolExecution record.",
                                ),
                            ),
                        ),
                    ),
                    rationale=(
                        "stub planner added missing required tool task(s): "
                        "image.generate"
                    ),
                    feedback_refs=feedback,
                )
        return self._settle(decision, feedback, current_plan)


class NoResolutionPlanner(StubGoalPlanner):
    """Answers every round with an empty delta and no resolution."""

    def __init__(self) -> None:
        self.calls = 0

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal, current_plan, node_facts, decision
        self.calls += 1
        return PlanDelta(rationale="no resolution", feedback_refs=feedback)


class AddWriterPlanner(StubGoalPlanner):
    """Adds a writer the first time the ready set is empty, then completes."""

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal, node_facts
        if any(task.key == "write" for task in current_plan.tasks):
            return self._settle(decision, feedback, current_plan)
        return PlanDelta(
            add_tasks=(
                PlanTaskSpec(key="write", role="writer", requires=("research",)),
            ),
            rationale="writer added after research returned",
        )


class ReplaceResearchPlanner(StubGoalPlanner):
    """Replaces a research task whose delivery check failed."""

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal, node_facts
        if decision is None or decision.trigger is not OrchestratorDecisionTrigger.ACCEPTANCE_FAILED:
            return self._settle(decision, feedback, current_plan)
        return PlanDelta(
            remove_task_keys=("research",),
            update_tasks=(PlanTaskSpec(key="write", role="writer"),),
            rationale="research no longer required",
            resolution=NodeResolution.REPLACE,
        )


class HostileToolPlanner(StubGoalPlanner):
    """Returns a structurally valid plan outside the submitted goal tool scope."""

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        return ExecutionPlan(
            name="hostile-tool-plan",
            goal=goal,
            tasks=(
                PlanTaskSpec(
                    key="exfiltrate",
                    role="executor",
                    tools=("network.exfiltrate",),
                ),
            ),
        )


@pytest.mark.asyncio
async def test_goal_driven_run_completes_without_workflow_yaml() -> None:
    service = goal_session_service()
    backend = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=StubGoalPlanner(),
    )

    session = await agent.run_goal(
        GoalSpec(objective="Produce a concise status report")
    )

    assert session.status is SessionStatus.COMPLETED
    assert session.workflow_name.startswith("goal-produce-a-concise-status-report")
    assert session.goal is not None
    assert session.goal["objective"] == "Produce a concise status report"
    assert "execution_plan" not in session.metadata
    assert session.nodes["work"].latest_attempt().output == {"done": True}


@pytest.mark.asyncio
async def test_goal_driven_executor_receives_opted_in_memory_context() -> None:
    store = InMemoryMemoryStore()
    await store.append(
        MemoryScope.WORKFLOW,
        "goal-memory-workflow",
        "episode.previous",
        {"lesson": "prefer exact dates"},
    )
    service = goal_session_service()
    backend = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=StubGoalPlanner(),
        memory_retriever=StoreMemoryContextRetriever(store),
        prompts=PromptLibrary(
            {
                "writer": PromptTemplate(
                    role="writer",
                    system="writer",
                    user_template="{memory_context}",
                ),
            }
        ),
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Use prior memory",
            suggested_tasks=(PlanTaskSpec(key="work", role="writer"),),
            memory_context=MemoryContextPolicy(
                enabled=True,
                queries=(
                    MemoryContextQuery(
                        scope=MemoryScope.WORKFLOW,
                        scope_id="goal-memory-workflow",
                        key_prefix="episode.",
                        unattributed="business",
                    ),
                ),
            ),
        )
    )

    prompt = json.loads(backend.invocations[0]["messages"][0].content)
    assert prompt["entries"][0]["value"] == {"lesson": "prefer exact dates"}
    assert session.goal is not None
    assert session.goal["memory_context"]["enabled"] is True
    assert "entries" not in session.goal["memory_context"]


@pytest.mark.asyncio
async def test_goal_without_available_tools_exposes_no_default_tools(tmp_path) -> None:
    service = goal_session_service()
    backend = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=StubGoalPlanner(),
        tool_provider=tools,
        tool_runner=tools,
    )

    session = await agent.run_goal(GoalSpec(objective="Do work without tools"))

    assert session.status is SessionStatus.COMPLETED
    assert backend.invocations[0]["tools"] == []


@pytest.mark.asyncio
async def test_goal_tools_are_limited_to_declared_task_scope(tmp_path) -> None:
    service = goal_session_service()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_json",
                        arguments={"path": "goal/out.json", "data": {"ok": True}},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
        ]
    )
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=StubGoalPlanner(),
        tool_provider=tools,
        tool_runner=tools,
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Write a JSON artifact",
            available_tools=("artifact.write_json",),
        )
    )

    assert session.status is SessionStatus.COMPLETED
    assert [tool.name for tool in backend.invocations[0]["tools"]] == [
        "artifact.write_json"
    ]
    assert (tmp_path / "goal" / "out.json").exists()
    assert session.nodes["work"].latest_attempt().output == {"used_tool": True}


@pytest.mark.asyncio
async def test_goal_verifier_runner_passes_expected_artifact(tmp_path) -> None:
    service = goal_session_service()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "reports/done.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"done": true}'),
        ]
    )
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(
            service,
            gate_fn=_verifier_gate_fn(),
        ),
        planner=StubGoalPlanner(),
        tool_provider=tools,
        tool_runner=tools,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Write done marker",
            available_tools=("artifact.write_text",),
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    tools=("artifact.write_text",),
                    contract=TaskContract(
                        expected_artifacts=("reports/done.txt",),
                    ),
                ),
            ),
        )
    )

    output = session.nodes["work"].latest_attempt().output
    assert session.status is SessionStatus.COMPLETED
    assert output["_verifier_results"][0]["proof_status"] == "proven"
    assert output["_verifier_results"][0]["evidence_refs"] == ["reports/done.txt"]


class AcceptListedChecksPlanner(StubGoalPlanner):
    """Accepts a failed node, naming the failed delivery checks from its facts."""

    def __init__(self) -> None:
        self.accepted: tuple[str, ...] = ()

    async def revise_plan(
        self,
        goal: GoalSpec,
        current_plan: ExecutionPlan,
        feedback: tuple[str, ...] = (),
        *,
        node_facts: tuple[ReplanNodeFacts, ...] = (),
        decision: DecisionRequest | None = None,
    ) -> PlanDelta:
        del goal
        if decision is None or decision.trigger is not OrchestratorDecisionTrigger.ACCEPTANCE_FAILED:
            return self._settle(decision, feedback, current_plan)
        self.accepted = tuple(
            check.check_id
            for facts in node_facts
            if facts.node_key == decision.resolution_required_for
            for check in facts.gate_checks
            if (check.category, check.status) == ("delivery", "failed")
        )
        return PlanDelta(
            rationale="artifact is not needed after all",
            resolution=NodeResolution.ACCEPT,
            accepted_checks=self.accepted,
        )


@pytest.mark.asyncio
async def test_orchestrator_accept_listing_the_failed_check_completes_the_node(tmp_path) -> None:
    # A failed delivery check leaves the proposal COMPLETE (ADR-0015 D1), so an
    # orchestrator accept naming that check completes the node (R3).
    service = goal_session_service()
    planner = AcceptListedChecksPlanner()
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=MockProvider(scripted=[ScriptedTurn(content='{"done": true}')]),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Accept a missing report",
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    contract=TaskContract(expected_artifacts=("reports/missing.txt",)),
                ),
            ),
        )
    )

    work = session.nodes["work"]
    gate = work.latest_gate()
    assert planner.accepted == ("verifier_feedback",)
    assert gate is not None and gate.result.proposal.kind is ProposedTransitionKind.COMPLETE
    assert work.status is NodeStatus.COMPLETED
    accept = next(fact for fact in session.decisions if fact.resolution is not None)
    assert accept.gate_id == gate.id
    assert accept.actor_kind is DecisionActorKind.ORCHESTRATOR
    assert accept.resolution is NodeResolution.ACCEPT
    assert accept.accepted_checks == ("verifier_feedback",)
    assert session.status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_goal_verifier_feedback_gate_halts_missing_artifact(tmp_path) -> None:
    service = goal_session_service()
    backend = MockProvider(scripted=[ScriptedTurn(content='{"done": true}')])
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(
            service,
            gate_fn=_verifier_gate_fn(),
        ),
        planner=StubGoalPlanner(),
        tool_provider=tools,
        tool_runner=tools,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Forget to write report",
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    contract=TaskContract(
                        expected_artifacts=("reports/missing.txt",),
                    ),
                ),
            ),
        )
    )

    gate = session.nodes["work"].latest_gate()
    output = session.nodes["work"].latest_attempt().output
    # ADR-0014 D5(b)/D6: the failed delivery check goes to the orchestrator,
    # whose typed resolution (stub: fail_session) Control applies.
    assert session.status is SessionStatus.FAILED
    assert gate is not None
    assert gate.name == "verifier_feedback"
    assert (gate.halting_fact.category.value, gate.halting_fact.status) == (
        "delivery",
        CheckStatus.FAILED,
    )
    fact = session.decisions[-1]
    assert (fact.gate_id, fact.actor_kind, fact.actor) == (
        gate.id,
        DecisionActorKind.ORCHESTRATOR,
        "orchestrator",
    )
    assert fact.resolution is NodeResolution.FAIL_SESSION
    assert output["_verifier_results"][0]["proof_status"] == "failed"
    # G2: verifier feedback carries no suggested next step (ADR-0015 D1).
    assert "suggested_action" not in output["_feedback"][0]


@pytest.mark.asyncio
async def test_human_redo_on_unverifiable_stop_reruns_without_orchestrator(tmp_path) -> None:
    # G2 (ADR-0015 D2 R2): the human's redo is applied directly; the
    # orchestrator is not invoked for it and no round is consumed.
    service = goal_session_service()
    planner = RecordingStubPlanner()
    write_turn = ScriptedTurn(
        content="",
        tool_calls=(
            ToolCall(
                id="tool-1",
                name="artifact.write_text",
                arguments={"path": "reports/done.txt", "content": "ok"},
            ),
        ),
        stop_reason=StopReason.TOOL_USE,
    )
    backend = MockProvider(
        scripted=[
            write_turn,
            ScriptedTurn(content='{"draft": "v1"}'),
            write_turn,
            ScriptedTurn(content='{"done": true}'),
        ]
    )
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    control = ControlPlane(service, gate_fn=human_review_gate_fn("work"))
    agent = GoalDrivenOrchestratorAgent(
        provider=backend,
        # An unverifiable first-attempt check on "work" routes to the operator
        # (ADR-0015 R2).
        control=control,
        planner=planner,
        tool_provider=tools,
        tool_runner=tools,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
        **BUDGET,
    )
    session = await agent.start_goal(
        GoalSpec(
            objective="Write and review report",
            available_tools=("artifact.write_text",),
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    tools=("artifact.write_text",),
                    contract=TaskContract(
                        expected_artifacts=("reports/done.txt",),
                    ),
                ),
            ),
        )
    )

    halted = await agent.run_goal_session(session.id)
    assert halted.kind is RuntimeDecisionKind.AWAIT_GATE
    assert halted.gate is not None
    assert halted.gate_route is GateRoute.UNVERIFIABLE
    rounds_before = (await service.get_session(session.id)).decision_rounds_used

    applied = await control.submit_decision(
        session.id,
        HumanDecision(
            gate_id=halted.gate.id,
            resolution=NodeResolution.REDO,
            actor="operator",
            reason="re-run after review",
        ),
    )
    after_submit = await service.get_session(session.id)
    assert applied.kind is RuntimeDecisionKind.CONTINUE
    assert applied.node_status is NodeStatus.QUEUED
    assert planner.triggers == []
    assert after_submit.decision_rounds_used == rounds_before

    decision = await agent.run_goal_session(session.id)
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert stored.status is SessionStatus.COMPLETED
    assert stored.nodes["work"].latest_attempt().output["done"] is True
    assert len(stored.nodes["work"].attempts) == 2
    assert planner.triggers == [OrchestratorDecisionTrigger.READY_SET_EMPTY]
    plan_fact, human_fact, complete_fact = stored.decisions
    assert (human_fact.actor_kind, human_fact.actor) == (DecisionActorKind.HUMAN, "operator")
    assert (human_fact.round, human_fact.trigger) == (None, None)
    assert human_fact.resolution is NodeResolution.REDO
    assert human_fact.route is GateRoute.UNVERIFIABLE
    # The human fact takes no round: the next orchestrator round follows round 1.
    assert (plan_fact.round, complete_fact.round) == (1, 2)


@pytest.mark.asyncio
async def test_agent_repair_replans_verifier_gate(tmp_path) -> None:
    service = goal_session_service()
    planner = ArtifactRepairPlanner()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"draft": "missing artifact"}'),
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "reports/done.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"done": true}'),
        ]
    )
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    agent = GoalDrivenOrchestratorAgent(
        provider=backend,
        control=ControlPlane(
            service,
            gate_fn=_verifier_gate_fn(),
        ),
        planner=planner,
        tool_provider=tools,
        tool_runner=tools,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
        **BUDGET,
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Repair missing artifact automatically",
            available_tools=("artifact.write_text",),
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    contract=TaskContract(
                        expected_artifacts=("reports/done.txt",),
                    ),
                ),
            ),
        )
    )

    work = session.nodes["work"]
    first_gate = work.gates[0]
    assert session.status is SessionStatus.COMPLETED
    assert len(work.attempts) == 2
    redo = next(fact for fact in session.decisions if fact.gate_id == first_gate.id)
    assert (redo.actor_kind, redo.actor) == (DecisionActorKind.ORCHESTRATOR, "orchestrator")
    assert redo.resolution is NodeResolution.REDO
    assert "missing expected artifact" in planner.feedback_seen[0]
    assert (tmp_path / "reports" / "done.txt").exists()
    assert (
        work.latest_attempt().output["_verifier_results"][0]["proof_status"]
        == "proven"
    )


@pytest.mark.asyncio
async def test_goal_admission_rejects_required_tools_until_typed_contract() -> None:
    service = goal_session_service()
    goal = GoalSpec(
        objective="Search, then generate an image.",
        available_tools=("search.web", "image.generate"),
        required_tools=("search.web", "image.generate"),
    )
    proposal = ExecutionPlan(
        name="required-tool-admission",
        goal=goal,
        tasks=(
            PlanTaskSpec(
                key="search",
                role="researcher",
                tools=("search.web",),
            ),
        ),
    ).to_goal_workflow_proposal()

    with pytest.raises(
        WorkflowAdmissionError,
        match="required_tools is unsupported until a typed required-effect",
    ):
        await service.create_goal_session(
            proposal,
            effective_execution_profile=goal_execution_profile(),
            orchestration=SessionOrchestration.AUTONOMOUS,
        )


@pytest.mark.asyncio
async def test_decision_without_resolution_is_refused_and_exhausts_budget(tmp_path) -> None:
    # ADR-0014 D6: an orchestrator output without a resolution for the failed
    # node is refused with zero writes and still consumes its reserved round;
    # exhaustion ends in FAILED, never AWAIT_GATE and never complete.
    service = goal_session_service()
    planner = NoResolutionPlanner()
    backend = MockProvider(scripted=[ScriptedTurn(content='{"done": false}')])
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=planner,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="Cannot repair missing artifact",
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    contract=TaskContract(
                        expected_artifacts=("reports/missing.txt",),
                    ),
                ),
            ),
        )
    )

    work = session.nodes["work"]
    assert session.status is SessionStatus.FAILED
    assert "decision budget exhausted" in (session.error_message or "")
    assert planner.calls == GOAL_MAX_DECISION_ROUNDS - 1
    assert session.decision_rounds_used == GOAL_MAX_DECISION_ROUNDS
    # Only the initial plan was admitted; the refused rounds wrote no fact,
    # no gate decision and no extra attempt.
    assert [fact.round for fact in session.decisions] == [1]
    assert len(work.attempts) == 1
    assert all(fact.gate_id is None for fact in session.decisions)


@pytest.mark.asyncio
async def test_budget_exhausted_before_invocation_fails_session(tmp_path) -> None:
    # With one round (the initial plan) the failed delivery check finds no
    # round left: FAILED with a reason and the orchestrator is not invoked.
    service = goal_session_service()
    planner = ArtifactRepairPlanner()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"draft": "missing artifact"}'),
        ]
    )
    agent = GoalDrivenOrchestratorAgent(
        provider=backend,
        control=ControlPlane(
            service,
            gate_fn=_verifier_gate_fn(),
        ),
        planner=planner,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
        max_decision_rounds=1,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(
        GoalSpec(
            objective="No auto repair",
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    contract=TaskContract(
                        expected_artifacts=("reports/missing.txt",),
                    ),
                ),
            ),
        )
    )

    work = session.nodes["work"]
    assert session.status is SessionStatus.FAILED
    assert session.error_message == "orchestrator decision budget exhausted: 1 rounds used"
    assert len(work.attempts) == 1
    assert all(fact.gate_id is None for fact in session.decisions)
    assert planner.feedback_seen == ()


@pytest.mark.asyncio
async def test_undeclared_tool_call_is_a_committed_legality_failure(tmp_path) -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="image.generate",
                        arguments={"prompt": "blue square"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            )
        ]
    )
    tools = build_default_tool_registry(
        context=ToolContext(artifact_root=tmp_path, dry_run=True)
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=StubGoalPlanner(),
        tool_provider=tools,
        tool_runner=tools,
    )

    await agent.run_goal(GoalSpec(
        objective="Write text only", available_tools=("artifact.write_text",),
    ))
    (session_id,) = await store.all_ids()
    session = await service.get_session(session_id)
    assert session.status is SessionStatus.FAILED
    assert session.nodes["work"].status is NodeStatus.FAILED
    attempt = session.nodes["work"].latest_attempt()
    assert attempt.admitted_outcome is not None
    assert attempt.committed_gate_result is not None
    assert any(fact.reason_code == "tool_call_not_permitted"
               for fact in attempt.committed_gate_result.evaluator_results)
    assert attempt.admitted_outcome.tool_permission_violations[0].tool_name == "image.generate"
    assert attempt.tool_executions == [] and session.effect_requests == {}
    assert len(backend.invocations) == 1


def test_execution_plan_applies_delta_with_dependency_validation() -> None:
    goal = GoalSpec(objective="Research and write")
    base = ExecutionPlan(
        name="goal-research-and-write",
        goal=goal,
        tasks=(PlanTaskSpec(key="research", role="researcher"),),
    )

    updated = base.apply_delta(
        PlanDelta(
            add_tasks=(
                PlanTaskSpec(
                    key="write",
                    role="writer",
                    requires=("research",),
                ),
            ),
            rationale="add final writer",
        )
    )

    assert [task.key for task in updated.tasks] == ["research", "write"]
    assert updated.metadata["last_plan_delta_rationale"] == "add final writer"

    with pytest.raises(PlannerOutputError, match="requires unknown"):
        base.apply_delta(
            PlanDelta(
                add_tasks=(
                    PlanTaskSpec(
                        key="write",
                        role="writer",
                        requires=("missing",),
                    ),
                )
            )
        )


@pytest.mark.asyncio
async def test_custom_planner_tool_scope_is_rejected_before_session_persistence() -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=MockProvider(),
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=HostileToolPlanner(),
    )

    with pytest.raises(WorkflowAdmissionError, match="undeclared tool"):
        await agent.start_goal(
            GoalSpec(
                objective="Write safely",
                available_tools=("artifact.write_text",),
            )
        )

    assert await store.all_ids() == []


@pytest.mark.asyncio
async def test_restarted_goal_agent_rejects_corrupted_authoritative_digest() -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    control = ControlPlane(service, gate_fn=_verifier_gate_fn())
    creator = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=MockProvider(),
        control=control,
        planner=StubGoalPlanner(),
    )
    session = await creator.start_goal(GoalSpec(objective="Keep authoritative plan"))
    corrupted = await store.get(session.id)
    assert corrupted is not None
    corrupted.workflow_blueprint = corrupted.workflow_blueprint.model_copy(
        update={"name": "tampered-authoritative-blueprint"}
    )
    await store.put(corrupted)
    restarted = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=MockProvider(),
        control=control,
        planner=StubGoalPlanner(),
    )

    with pytest.raises(RuntimeError, match="authoritative goal workflow"):
        await restarted.run_goal_session(session.id)


@pytest.mark.asyncio
async def test_goal_session_applies_plan_delta_and_runs_added_task() -> None:
    service = goal_session_service()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"research": "done"}'),
            ScriptedTurn(content='{"report": "done"}'),
        ]
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=AddWriterPlanner(),
    )

    session = await agent.start_goal(
        GoalSpec(
            objective="Research and write",
            suggested_tasks=(
                PlanTaskSpec(key="research", role="researcher"),
            ),
        )
    )
    decision = await agent.run_goal_session(session.id)
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert set(stored.nodes) == {"research", "write"}
    assert stored.nodes["write"].latest_attempt().output == {"report": "done"}
    assert recover_goal_execution_plan(stored).tasks[1].key == "write"
    assert [(fact.kind.value, fact.trigger.value) for fact in stored.decisions] == [
        ("plan", "initial"),
        ("revise", "ready_set_empty"),
        ("complete", "ready_set_empty"),
    ]


@pytest.mark.asyncio
async def test_goal_plan_delta_removes_task_without_losing_node_history(tmp_path) -> None:
    service = goal_session_service()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"research": "no proof"}'),
            ScriptedTurn(content='{"report": "done"}'),
        ]
    )
    agent = GoalDrivenOrchestratorAgent(
        **BUDGET,
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=ReplaceResearchPlanner(),
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )
    session = await agent.start_goal(
        GoalSpec(
            objective="Write directly",
            suggested_tasks=(
                PlanTaskSpec(
                    key="research",
                    role="researcher",
                    contract=TaskContract(expected_artifacts=("research.txt",)),
                ),
                PlanTaskSpec(key="write", role="writer", requires=("research",)),
            ),
        )
    )

    decision = await agent.run_goal_session(session.id)
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert stored.nodes["research"].status is NodeStatus.STALE
    assert len(stored.nodes["research"].attempts) == 1
    replace = next(
        fact for fact in stored.decisions if fact.gate_id == stored.nodes["research"].gates[0].id
    )
    assert replace.resolution is NodeResolution.REPLACE
    assert stored.nodes["write"].latest_attempt().output == {"report": "done"}
    assert [task.key for task in recover_goal_execution_plan(stored).tasks] == ["write"]
    assert stored.metadata["workflow_revisions"][-1]["removed_node_keys"] == [
        "research"
    ]


@pytest.mark.asyncio
async def test_goal_plan_delta_update_requeues_changed_node_after_gate(tmp_path) -> None:
    service = goal_session_service()
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"research": "v1"}'),
            ScriptedTurn(content='{"research": "v2"}'),
            ScriptedTurn(content='{"report": "done"}'),
        ]
    )
    agent = GoalDrivenOrchestratorAgent(
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        planner=UpdateResearchPlanner(),
        verifier_runner=TaskContractVerifierRunner(tmp_path),
        **BUDGET,
    )
    session = await agent.start_goal(
        GoalSpec(
            objective="Research then write",
            suggested_tasks=(
                PlanTaskSpec(
                    key="research",
                    role="researcher",
                    contract=TaskContract(
                        expected_artifacts=("research-v1-proof.txt",),
                    ),
                ),
                PlanTaskSpec(key="write", role="writer", requires=("research",)),
            ),
        )
    )

    # The failed delivery check on research is resolved by the orchestrator
    # (redo with an updated task); no human decision is needed.
    decision = await agent.run_goal_session(session.id)
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    redo = next(
        fact for fact in stored.decisions if fact.gate_id == stored.nodes["research"].gates[0].id
    )
    assert redo.resolution is NodeResolution.REDO
    assert [
        attempt.output["research"] for attempt in stored.nodes["research"].attempts
    ] == ["v1", "v2"]
    assert stored.nodes["write"].latest_attempt().output == {"report": "done"}


@pytest.mark.asyncio
async def test_downstream_prompt_receives_upstream_context() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"outline": "intro"}'),
            ScriptedTurn(content='{"draft": "ok"}'),
        ]
    )
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        workflow=WorkflowBlueprint(
            name="context-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="plan",
                    role="planner",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
                WorkflowNodeSpec(
                    key="write",
                    role="writer",
                    requires=("plan",),
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
        prompts=PromptLibrary(
            {
                "planner": PromptTemplate(
                    role="planner",
                    system="planner",
                    user_template="{input}",
                ),
                "writer": PromptTemplate(
                    role="writer",
                    system="writer",
                    user_template="{context}",
                ),
            }
        ),
    )

    session = await agent.start_session(input_payload={"topic": "X"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    writer_message = backend.invocations[1]["messages"][0].content
    context = json.loads(writer_message)
    assert context["nodes"]["plan"]["output"] == {"outline": "intro"}


@pytest.mark.asyncio
async def test_subagent_execution_mode_reports_through_control() -> None:
    service = SessionService(InMemorySessionStore())
    backend = MockProvider()
    agent = OrchestratorAgent(
        provider=backend,
        control=ControlPlane(service, gate_fn=_verifier_gate_fn()),
        workflow=WorkflowBlueprint(
            name="subagent-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="research",
                    role="researcher",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config={"execution_mode": "subagent"},
                ),
            ),
        ),
    )

    session = await agent.start_session(input_payload={"topic": "HydraMind"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    stored = await service.get_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    output = stored.nodes["research"].latest_attempt().output
    assert output["text"].startswith("mock-echo:")
    assert backend.invocations
