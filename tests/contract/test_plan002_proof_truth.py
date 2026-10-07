"""PLAN-002 mandatory obligations require configured proof producers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hydramind.control import (
    ControlPlane,
    GoalArtifactQualityContract,
    InMemorySessionStore,
    OrchestratorDecision,
    OrchestratorDecisionRefusedError,
    OrchestratorDecisionTrigger,
    SessionService,
    TaskContract,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_contracts import (
    BUILTIN_REQUIRED_PROFILE_REF,
    BUILTIN_REQUIRED_PROFILE_VERSION,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.verifier_contracts import gate_policy_for_task_contract
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    ModelGoalPlanner,
    OrchestratorAgent,
)
from hydramind.orchestration.planning_contracts import (
    PlannerOutputError,
    validate_goal_workflow_proposal,
)
from hydramind.runtime import create_queued_goal_session, run_workflow_file
from hydramind.runtime_verification import build_default_goal_verifier_runner
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import GOAL_DECISION_ROUNDS_THRESHOLD, GOAL_MAX_DECISION_ROUNDS

# Test-supplied decision budget (ADR-0014 D7); src has no default.
BUDGET: dict[str, Any] = {
    "max_decision_rounds": GOAL_MAX_DECISION_ROUNDS,
    "decision_rounds_threshold": GOAL_DECISION_ROUNDS_THRESHOLD,
}
# One round for the initial plan, one for the revise under test.
REVISE_ONCE: dict[str, Any] = {"max_decision_rounds": 2, "decision_rounds_threshold": 0}

# A semantic rubric is not a proof obligation (ADR-0015 D7); declaring one is refused.
RUBRIC_DECLARATION: dict[str, Any] = {
    "checks": [{"name": "clarity", "description": "clear answer", "min_score": 0.6}],
}
UNSUPPORTED = {
    "quality.min_length": TaskContract(quality_contract=GoalArtifactQualityContract(min_length=1)),
    "quality.required_sections": TaskContract(
        quality_contract=GoalArtifactQualityContract(required_sections=("Results",))
    ),
    "quality.reference_urls": TaskContract(
        quality_contract=GoalArtifactQualityContract(min_reference_urls=1)
    ),
    "quality.image_refs": TaskContract(
        quality_contract=GoalArtifactQualityContract(min_image_refs=1)
    ),
    "quality.local_image_refs": TaskContract(
        quality_contract=GoalArtifactQualityContract(min_local_image_refs=1)
    ),
    "task.acceptance_criteria": TaskContract(acceptance_criteria=("must be accurate",)),
    "task.negative_cases": TaskContract(negative_cases=("no unsupported claim",)),
    "missing.verifier": TaskContract(verifier_refs=("missing.verifier",)),
}


def contract_for(case: str) -> TaskContract:
    return UNSUPPORTED[case].model_copy(update={"expected_artifacts": ("out.txt",)})


def blueprint(contract: TaskContract) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="proof-truth",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="executor",
                gate_policy=gate_policy_for_task_contract(contract),
                config={"task_contract": contract.model_dump(mode="json")},
            ),
        ),
    )


def control_pair() -> tuple[ControlPlane, SessionService]:
    service = SessionService(
        InMemorySessionStore(), goal_workflow_admission=validate_goal_workflow_proposal
    )
    gate = GateRegistry(
        [VerifierFeedbackEvaluator()],
        profile_ref=BUILTIN_REQUIRED_PROFILE_REF,
        profile_version=BUILTIN_REQUIRED_PROFILE_VERSION,
    )
    return ControlPlane(service, gate_fn=gate.to_gate_fn()), service


def plan_payload(contract: TaskContract | None = None, *, delta: bool = False) -> str:
    task: dict[str, Any] = {"key": "work", "role": "executor", "execution_mode": "direct"}
    if contract is not None:
        task.update(contract.model_dump(mode="json", exclude={"quality_contract", "metadata"}))
        if contract.quality_contract is not None:
            task["goal_quality_target"] = True
    return json.dumps({"update_tasks" if delta else "tasks": [task]})


@pytest.mark.asyncio
@pytest.mark.parametrize("case", UNSUPPORTED)
@pytest.mark.parametrize("entry", ["static-file", "direct-agent", "queued-goal"])
async def test_unsupported_obligation_rejected_before_task_effect(
    case: str,
    entry: str,
    tmp_path: Path,
) -> None:
    contract = contract_for(case)
    (tmp_path / "out.txt").write_text("existing artifact", encoding="utf-8")
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                content=(plan_payload(contract) if entry == "queued-goal" else "task output")
            ),
            ScriptedTurn(content=plan_payload(contract)),
        ]
    )
    error = None
    admitted = None
    try:
        if entry == "static-file":
            path = tmp_path / "workflow.yaml"
            path.write_text(
                json.dumps(blueprint(contract).model_dump(mode="json")), encoding="utf-8"
            )
            admitted = await run_workflow_file(
                path, provider=provider, env_file=None, artifact_root=tmp_path
            )
        elif entry == "queued-goal":
            admitted = await create_queued_goal_session(
                GoalSpec(objective="deliver artifact", quality_contract=contract.quality_contract),
                provider=provider,
                env_file=None,
                planner_name="model",
                artifact_root=tmp_path,
            )
        else:
            control, _ = control_pair()
            agent = OrchestratorAgent(
                provider,
                control,
                blueprint(contract),
                verifier_runner=build_default_goal_verifier_runner(artifact_root=tmp_path),
            )
            admitted = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
            await agent.run_session(admitted.id)
    except (WorkflowAdmissionError, PlannerOutputError) as exc:
        error = exc
    facts = {
        "case": case,
        "entry": entry,
        "calls": len(provider.invocations),
        "admitted": admitted is not None,
        "error": str(error),
    }
    assert error is not None, facts
    # A user-declared quality obligation is refused at goal admission before any
    # model call (C3); a planner-declared obligation is invalid model output and
    # is repaired once before the refusal.
    user_declared = contract.quality_contract is not None
    expected_calls = 2 if entry == "queued-goal" and not user_declared else 0
    assert len(provider.invocations) == expected_calls, facts
    if entry == "queued-goal" and user_declared:
        assert type(error).__name__ == "WorkflowAdmissionError", facts
    assert all(call["role"] == "planner" for call in provider.invocations), facts
    assert "unsupported" in str(error).lower() or "producer" in str(error).lower(), facts


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["task.acceptance_criteria", "missing.verifier"])
async def test_revision_rejects_unsupported_proof_without_session_mutation(
    case: str,
    tmp_path: Path,
) -> None:
    provider = MockProvider(
        scripted=[
            ScriptedTurn(content=plan_payload()),
            ScriptedTurn(content='{"done": true}'),
            ScriptedTurn(content=plan_payload(contract_for(case), delta=True)),
        ]
    )
    control, service = control_pair()
    observer = ListObserver()
    agent = GoalDrivenOrchestratorAgent(
        **REVISE_ONCE,
        provider=provider,
        control=control,
        planner=ModelGoalPlanner(provider, max_json_repairs=0),
        emitter=Emitter([observer]),
        verifier_runner=build_default_goal_verifier_runner(artifact_root=tmp_path),
    )
    session = await agent.start_goal(GoalSpec(objective="deliver artifact"))
    await agent.run_goal_session(session.id)
    stored = await service.get_session(session.id)
    refused = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    # The unproducible revision is refused with zero writes (blueprint and
    # facts unchanged); its round stays consumed and the budget ends the session.
    assert len(refused) == 1, {"case": case, "calls": len(provider.invocations)}
    error = str(refused[0].detail["error"]).lower()
    assert "unsupported" in error or "producer" in error
    assert stored.workflow_blueprint == session.workflow_blueprint
    assert [fact.round for fact in stored.orchestrator_decisions] == [1]
    assert stored.status.value == "failed"
    assert len(provider.invocations) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("containment", [False, True])
async def test_direct_api_without_runner_cannot_admit_obligation(
    containment: bool,
    tmp_path: Path,
) -> None:
    contract = TaskContract(
        expected_artifacts=("out.txt",),
        quality_contract=GoalArtifactQualityContract() if containment else None,
    )
    control, _ = control_pair()
    provider = MockProvider()
    error = None
    try:
        agent = OrchestratorAgent(provider, control, blueprint(contract), verifier_runner=None)
        await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    except WorkflowAdmissionError as exc:
        error = exc
    assert error is not None, {"containment": containment, "provider_calls": len(provider.invocations)}
    assert provider.invocations == []

@pytest.mark.asyncio
async def test_inert_quality_container_does_not_invent_a_proof_obligation() -> None:
    quality = GoalArtifactQualityContract(local_asset_refs_under_artifact_root=False)
    contract = TaskContract(quality_contract=quality)
    control, service = control_pair()
    provider = MockProvider(scripted=[ScriptedTurn(content="done")])
    agent = OrchestratorAgent(provider, control, blueprint(contract), verifier_runner=None)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status.value == "completed", stored.nodes["work"].latest_attempt()
    assert stored.workflow_blueprint.nodes[0].config["task_contract"] == contract.model_dump(mode="json")
    assert len(provider.invocations) == 1



@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["exists", "containment"])
@pytest.mark.parametrize("explicit_refs", [False, True])
async def test_supported_configured_producers_can_finish(kind: str, explicit_refs: bool, tmp_path: Path) -> None:
    (tmp_path / "out.txt").write_text("An explicit artifact.", encoding="utf-8")
    quality = None if kind == "exists" else GoalArtifactQualityContract()
    contract = TaskContract(expected_artifacts=("out.txt",), quality_contract=quality)
    from hydramind.control.verifier_contracts import (
        persisted_contract_provenance,
        required_verifier_refs,
    )
    if explicit_refs:
        contract = contract.model_copy(update={"verifier_refs": tuple(sorted(required_verifier_refs(contract)))})
    provider = MockProvider(scripted=[ScriptedTurn(content="artifact ready")])
    control, service = control_pair()
    agent = OrchestratorAgent(
        provider,
        control,
        blueprint(contract),
        verifier_runner=build_default_goal_verifier_runner(artifact_root=tmp_path),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status.value == "completed"
    assert len(provider.invocations) == 1
    attempt = stored.nodes["work"].latest_attempt()
    assert attempt is not None and attempt.committed_gate_result is not None
    assert attempt.committed_gate_result.authorized_proposal_digest is not None
    evidence = attempt.admitted_outcome.verifier_evidence
    provenance = persisted_contract_provenance(session=stored, node_key="work")
    assert {item.evaluator_ref for item in evidence} == required_verifier_refs(contract)
    assert all(item.proof_status.value == "proven" for item in evidence)
    assert all(item.task_contract_digest == provenance.task_contract_digest for item in evidence)
    assert all(item.quality_contract_digest == provenance.quality_contract_digest for item in evidence)

@pytest.mark.asyncio
async def test_duplicate_proof_producer_is_rejected_before_task_effect(tmp_path: Path) -> None:
    from hydramind.orchestration import CompositeVerifierRunner, TaskContractVerifierRunner

    (tmp_path / "out.txt").write_text("A real artifact.", encoding="utf-8")
    contract = TaskContract(expected_artifacts=("out.txt",))
    provider = MockProvider(scripted=[ScriptedTurn(content="artifact ready")])
    runner = CompositeVerifierRunner(
        (TaskContractVerifierRunner(tmp_path), TaskContractVerifierRunner(tmp_path))
    )
    control, _ = control_pair()
    with pytest.raises(WorkflowAdmissionError, match="producer"):
        agent = OrchestratorAgent(provider, control, blueprint(contract), verifier_runner=runner)
        session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
        await agent.run_session(session.id)
    assert provider.invocations == []


def test_quality_contract_declaring_semantic_rubric_is_refused_not_dropped(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from hydramind.orchestration import load_goal_quality_contract

    declared = {"min_length": 0, "semantic_rubric": RUBRIC_DECLARATION}
    with pytest.raises(ValidationError, match="semantic_rubric"):
        GoalArtifactQualityContract.model_validate(declared)
    with pytest.raises(ValidationError, match="semantic_rubric"):
        TaskContract.model_validate({"quality_contract": declared})
    with pytest.raises(ValidationError, match="semantic_rubric"):
        GoalSpec.model_validate({"objective": "deliver", "quality_contract": declared})
    path = tmp_path / "quality.json"
    path.write_text(json.dumps(declared), encoding="utf-8")
    with pytest.raises(ValueError, match="semantic_rubric"):
        load_goal_quality_contract(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["static-create", "static-revision", "goal-create"])
async def test_semantic_rubric_declaration_is_refused_without_session_write(entry: str) -> None:
    from hydramind.control import WorkflowRevision
    from tests.goal_control import goal_execution_profile

    raw_contract = {
        "expected_artifacts": ["out.txt"],
        "quality_contract": {"semantic_rubric": RUBRIC_DECLARATION},
    }
    declared = blueprint(TaskContract(expected_artifacts=("out.txt",)))
    declared = declared.model_copy(update={"nodes": (
        declared.nodes[0].model_copy(update={"config": {"task_contract": raw_contract}}),
    )})
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=validate_goal_workflow_proposal)
    session = None
    before = None
    if entry == "static-revision":
        session = await service.create_session(
            blueprint(TaskContract()), orchestration=SessionOrchestration.DECLARED
        )
        before = (await service.get_session(session.id)).model_dump(mode="json")
    # Goal admission parses the contract (pydantic refusal); workflow admission
    # refuses it with its dedicated type.
    expected: type[Exception] = ValidationError if entry == "goal-create" else WorkflowAdmissionError
    with pytest.raises(expected, match="semantic_rubric"):
        if entry == "static-create":
            await service.create_session(declared, orchestration=SessionOrchestration.DECLARED)
        elif entry == "static-revision":
            assert session is not None
            await service.apply_workflow_revision(session.id, WorkflowRevision(
                expected_base_digest=session.workflow_digest, revised_blueprint=declared,
            ))
        else:
            proposal = goal_proposal(TaskContract(expected_artifacts=("out.txt",)))
            goal_node = proposal.blueprint.nodes[0]
            goal_blueprint = proposal.blueprint.model_copy(update={"nodes": (
                goal_node.model_copy(update={"config": {**goal_node.config, "task_contract": raw_contract}}),
            )})
            await service.create_goal_session(
                proposal.model_copy(update={"blueprint": goal_blueprint}),
                effective_execution_profile=goal_execution_profile(),
                orchestration=SessionOrchestration.AUTONOMOUS,
            )
    if session is None:
        assert await store.all_ids() == []
    else:
        assert (await service.get_session(session.id)).model_dump(mode="json") == before

def goal_proposal(contract: TaskContract) -> Any:
    from hydramind.control import GoalWorkflowProposal
    from hydramind.orchestration import ExecutionPlan, PlanTaskSpec

    goal = GoalSpec(objective="deliver artifact")
    plan = ExecutionPlan(name="proof-truth", goal=goal, tasks=(
        PlanTaskSpec(key="work", role="executor", execution_mode="direct", contract=contract),
    ))
    return GoalWorkflowProposal(goal=goal.model_dump(mode="json"), blueprint=plan.to_blueprint())


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [*UNSUPPORTED,
    "inactive-exists", "inactive-containment", "internal-provenance",
])
@pytest.mark.parametrize("entry", ["static-create", "static-revision", "goal-create", "goal-revision"])
async def test_storage_only_public_admission_rejects_unproducible_obligations(case: str, entry: str) -> None:
    from hydramind.control import WorkflowRevision
    from tests.goal_control import goal_execution_profile

    extras = {
        "inactive-exists": TaskContract(verifier_refs=("artifact.exists",)),
        "inactive-containment": TaskContract(quality_contract=GoalArtifactQualityContract()),
        "internal-provenance": TaskContract(verifier_refs=("task_contract.provenance",)),
    }
    contract = extras[case] if case in extras else contract_for(case)
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=validate_goal_workflow_proposal)
    session = None
    before = None
    if entry.endswith("revision"):
        session = (
            await service.create_goal_session(goal_proposal(TaskContract()), effective_execution_profile=goal_execution_profile(), orchestration=SessionOrchestration.AUTONOMOUS)
            if entry.startswith("goal")
            else await service.create_session(blueprint(TaskContract()), orchestration=SessionOrchestration.DECLARED)
        )
        if entry.startswith("goal"):
            await service.mark_session_running(session.id)
            session = await service.reserve_decision_round(session.id)
        before = (await service.get_session(session.id)).model_dump(mode="json")
    # An orchestrator revision is refused as a counted round, the rest by admission.
    refusal: type[Exception] = (
        OrchestratorDecisionRefusedError if entry == "goal-revision" else WorkflowAdmissionError
    )
    with pytest.raises(refusal, match=r"unsupported|producer"):
        if entry == "static-create":
            await service.create_session(blueprint(contract), orchestration=SessionOrchestration.DECLARED)
        elif entry == "goal-create":
            await service.create_goal_session(goal_proposal(contract), effective_execution_profile=goal_execution_profile(), orchestration=SessionOrchestration.AUTONOMOUS)
        elif entry == "static-revision":
            await service.apply_workflow_revision(session.id, WorkflowRevision(
                expected_base_digest=session.workflow_digest, revised_blueprint=blueprint(contract),
            ))
        else:
            await service.commit_orchestrator_decision(session.id, OrchestratorDecision(
                round=session.decision_rounds_used,
                trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
                expected_base_digest=session.workflow_digest,
                delta_digest="sha256:" + "d" * 64,
                revision=goal_proposal(contract),
            ))
    if session is None:
        assert await store.all_ids() == []
    else:
        assert (await service.get_session(session.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["direct", "goal-initial", "goal-revision", "direct-resume", "goal-resume"])
@pytest.mark.parametrize("kind", ["none", "incomplete"])
async def test_actual_runner_coverage_is_required_at_each_execution_entry(
    entry: str, kind: str, tmp_path: Path,
) -> None:
    from hydramind.control import SqliteSessionStore
    from hydramind.orchestration import PlanDelta, PlanTaskSpec, TaskContractVerifierRunner

    # Artifact-root containment has no producer in TaskContractVerifierRunner alone.
    contract = TaskContract(expected_artifacts=("out.txt",), quality_contract=GoalArtifactQualityContract())
    runner = None if kind == "none" else TaskContractVerifierRunner(tmp_path)
    provider = MockProvider(scripted=[ScriptedTurn(content=plan_payload(contract))])
    control, service = control_pair()
    if entry == "direct":
        with pytest.raises(WorkflowAdmissionError, match="producer"):
            OrchestratorAgent(provider, control, blueprint(contract), verifier_runner=runner)
        assert provider.invocations == []
        return
    if entry == "direct-resume":
        stored = await service.create_session(blueprint(contract), orchestration=SessionOrchestration.DECLARED)
        before = (await service.get_session(stored.id)).model_dump(mode="json")
        # Constructor workflow is harmless; the persisted resumed workflow is not.
        agent = OrchestratorAgent(provider, control, blueprint(TaskContract()), verifier_runner=runner)
        with pytest.raises(WorkflowAdmissionError, match="producer"):
            await agent.run_session(stored.id)
        assert (await service.get_session(stored.id)).model_dump(mode="json") == before
        assert provider.invocations == []
        return
    if entry == "goal-initial":
        agent = GoalDrivenOrchestratorAgent(**BUDGET, provider=provider, control=control, verifier_runner=runner)
        with pytest.raises(WorkflowAdmissionError, match="producer"):
            await agent.start_goal(GoalSpec(objective="deliver artifact", quality_contract=contract.quality_contract))
        assert len(provider.invocations) == 1 and provider.invocations[0]["role"] == "planner"
        return
    if entry == "goal-revision":
        provider = MockProvider(scripted=[
            ScriptedTurn(content=plan_payload()),
            ScriptedTurn(content='{"done": true}'),
        ])
        model_planner = ModelGoalPlanner(provider)

        class DeltaPlanner:
            initial_plan = model_planner.initial_plan

            async def revise_plan(self, *args: Any, **kwargs: Any) -> PlanDelta:
                del args, kwargs
                return PlanDelta(update_tasks=(
                    PlanTaskSpec(key="work", role="executor", execution_mode="direct", contract=contract),
                ))

        observer = ListObserver()
        agent = GoalDrivenOrchestratorAgent(**REVISE_ONCE, provider=provider, control=control,
            planner=DeltaPlanner(), verifier_runner=runner, emitter=Emitter([observer]))
        stored = await agent.start_goal(GoalSpec(objective="deliver artifact"))
        await agent.run_goal_session(stored.id)
        after = await service.get_session(stored.id)
        refused = [event for event in observer.events
            if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED]
        assert len(refused) == 1 and "producer" in str(refused[0].detail["error"])
        assert after.workflow_blueprint == stored.workflow_blueprint
        assert [fact.round for fact in after.orchestrator_decisions] == [1]
        assert len(provider.invocations) == 2
        return
    path = tmp_path / "resume.sqlite"
    service = SessionService(SqliteSessionStore(path), goal_workflow_admission=validate_goal_workflow_proposal)
    control = ControlPlane(service, gate_fn=control._gate_fn)
    ready = GoalDrivenOrchestratorAgent(**BUDGET, provider=provider, control=control,
        verifier_runner=build_default_goal_verifier_runner(artifact_root=tmp_path))
    stored = await ready.start_goal(GoalSpec(objective="deliver artifact", quality_contract=contract.quality_contract))
    before = (await service.get_session(stored.id)).model_dump(mode="json")
    reopened = SessionService(SqliteSessionStore(path), goal_workflow_admission=validate_goal_workflow_proposal)
    fresh_provider = MockProvider()
    resumed = GoalDrivenOrchestratorAgent(**BUDGET, provider=fresh_provider, control=ControlPlane(reopened),
        verifier_runner=runner)
    with pytest.raises(WorkflowAdmissionError, match="producer"):
        await resumed.run_goal_session(stored.id)
    assert fresh_provider.invocations == []
    assert (await reopened.get_session(stored.id)).model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_capability_declaration_is_not_gate_proof(tmp_path: Path) -> None:
    class EmptyVerifier:
        def __init__(self) -> None:
            self.calls = 0

        def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
            assert contract.expected_artifacts == ("out.txt",)
            return ("artifact.exists",)

        async def verify(self, *, session: Any, node_config: Any, report: Any) -> Any:
            self.calls += 1
            return report

    runner = EmptyVerifier()
    provider = MockProvider(scripted=[ScriptedTurn(content="claims artifact complete")])
    control, service = control_pair()
    agent = OrchestratorAgent(provider, control, blueprint(TaskContract(expected_artifacts=("out.txt",))),
        verifier_runner=runner)
    assert runner.calls == 0
    stored = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(stored.id)
    session = await service.get_session(stored.id)
    attempt = session.nodes["work"].latest_attempt()
    assert runner.calls == 1 and len(provider.invocations) == 1
    assert session.status.value == "waiting_gate"
    assert attempt.committed_gate_result.authorized_proposal_digest is None
    assert {
        (item.status.value, item.reason_code)
        for item in attempt.committed_gate_result.evaluator_results
    } >= {("unverifiable", "evaluator_returned_no_result")}


@pytest.mark.asyncio
async def test_goal_constraints_and_success_criteria_remain_agent_inputs() -> None:
    goal = GoalSpec(objective="deliver", constraints=("do not invent citations",),
        success_criteria=("clear explanation",))
    provider = MockProvider(scripted=[ScriptedTurn(content=plan_payload())])
    control, service = control_pair()
    agent = GoalDrivenOrchestratorAgent(**BUDGET, provider=provider, control=control, verifier_runner=None)
    stored = await agent.start_goal(goal)
    session = await service.get_session(stored.id)
    assert session.goal["constraints"] == list(goal.constraints)
    assert session.goal["success_criteria"] == list(goal.success_criteria)
    assert "task_contract" not in session.workflow_blueprint.nodes[0].config
    assert "do not invent citations" in provider.invocations[0]["messages"][0].content


@pytest.mark.asyncio
async def test_explicit_required_gate_is_not_downgraded_for_inert_contract() -> None:
    from hydramind.control import BUILTIN_REQUIRED_GATE_POLICY

    contract = TaskContract(quality_contract=GoalArtifactQualityContract(local_asset_refs_under_artifact_root=False))
    workflow = blueprint(contract)
    workflow = workflow.model_copy(update={"nodes": (
        workflow.nodes[0].model_copy(update={"gate_policy": BUILTIN_REQUIRED_GATE_POLICY}),
    )})
    provider = MockProvider(scripted=[ScriptedTurn(content="done")])
    control, service = control_pair()
    agent = OrchestratorAgent(provider, control, workflow, verifier_runner=None)
    stored = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(stored.id)
    session = await service.get_session(stored.id)
    assert session.workflow_blueprint.nodes[0].gate_policy == BUILTIN_REQUIRED_GATE_POLICY
    assert session.status.value == "waiting_gate"
    assert session.nodes["work"].latest_attempt().committed_gate_result.authorized_proposal_digest is None

@pytest.mark.asyncio
@pytest.mark.parametrize("race", [False, True])
async def test_goal_revision_validates_exact_snapshot_candidate_and_retains_stale_base_guard(
    race: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hydramind.control import GoalWorkflowProposal
    from hydramind.orchestration import TaskContractVerifierRunner

    class RecordingRunner:
        def __init__(self) -> None:
            self.validated: list[TaskContract] = []
            self.delegate = TaskContractVerifierRunner(tmp_path)

        def proof_refs(self, contract: TaskContract) -> tuple[str, ...]:
            self.validated.append(contract)
            return self.delegate.proof_refs(contract)

        async def verify(self, **kwargs: Any) -> Any:
            return await self.delegate.verify(**kwargs)

    class StopError(Exception):
        pass

    contract = TaskContract(expected_artifacts=("out.txt",))
    runner = RecordingRunner()
    provider = MockProvider(scripted=[
        ScriptedTurn(content=plan_payload()),
        ScriptedTurn(content='{"done": true}'),
        ScriptedTurn(content=plan_payload(contract, delta=True)),
    ])
    control, service = control_pair()
    agent = GoalDrivenOrchestratorAgent(**BUDGET, provider=provider, control=control, verifier_runner=runner)
    original = await agent.start_goal(GoalSpec(objective="deliver artifact"))
    committed = control.consume_orchestrator_decision
    submitted: list[OrchestratorDecision] = []
    concurrent_snapshot = None
    refusal: list[Exception] = []

    async def intercept(session_id: str, decision: OrchestratorDecision) -> Any:
        nonlocal concurrent_snapshot
        submitted.append(decision)
        assert decision.revision is not None
        candidate_contract = TaskContract.model_validate(
            decision.revision.blueprint.nodes[0].config["task_contract"]
        )
        assert runner.validated == [candidate_contract]
        assert decision.expected_base_digest == original.workflow_digest
        if race:
            # A concurrent owner commits its own admitted round first.
            reserved = await service.reserve_decision_round(session_id)
            old_node = original.workflow_blueprint.nodes[0]
            concurrent_blueprint = original.workflow_blueprint.model_copy(update={
                "nodes": (old_node.model_copy(update={"description": "concurrent owner update"}),),
            })
            await service.commit_orchestrator_decision(session_id, OrchestratorDecision(
                round=reserved.decision_rounds_used,
                trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
                expected_base_digest=original.workflow_digest,
                delta_digest="sha256:" + "c" * 64,
                revision=GoalWorkflowProposal(goal=original.goal, blueprint=concurrent_blueprint,
                    plan_annotations=original.goal_plan_annotations),
            ))
            concurrent_snapshot = (await service.get_session(session_id)).model_dump(mode="json")
            try:
                await committed(session_id, decision)
            except OrchestratorDecisionRefusedError as exc:
                refusal.append(exc)
            raise StopError
        await committed(session_id, decision)
        raise StopError

    monkeypatch.setattr(control, "consume_orchestrator_decision", intercept)
    with pytest.raises(StopError):
        await agent.run_goal_session(original.id)
    stored = await service.get_session(original.id)
    if race:
        assert len(refusal) == 1
        assert stored.model_dump(mode="json") == concurrent_snapshot
    else:
        assert submitted[0].revision is not None
        assert stored.workflow_blueprint == submitted[0].revision.blueprint
        assert stored.workflow_blueprint.nodes[0].config["task_contract"] == contract.model_dump(mode="json")
    assert len(submitted) == 1 and runner.validated == [contract]
    assert len(provider.invocations) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["exists", "containment"])
async def test_actual_obligations_remain_forbidden_on_no_gate_nodes(kind: str) -> None:
    from hydramind.control import BUILTIN_NO_GATE_POLICY

    contract = TaskContract(expected_artifacts=("out.txt",), quality_contract=(
        None if kind == "exists" else GoalArtifactQualityContract()
    ))
    workflow = blueprint(contract)
    workflow = workflow.model_copy(update={"nodes": (
        workflow.nodes[0].model_copy(update={"gate_policy": BUILTIN_NO_GATE_POLICY}),
    )})
    store = InMemorySessionStore()
    with pytest.raises(WorkflowAdmissionError, match="NO_GATE_REQUIRED"):
        await SessionService(store).create_session(workflow, orchestration=SessionOrchestration.DECLARED)
    assert await store.all_ids() == []
