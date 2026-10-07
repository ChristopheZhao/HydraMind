"""Verifier proof coverage and provenance tests."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ArtifactVerificationEvidence,
    ExecutionEpisodeOutcome,
    GoalArtifactQualityContract,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SemanticCheckEvidence,
    SemanticInvocationEvidence,
    SemanticInvocationPhase,
    SemanticRubric,
    SemanticRubricCheck,
    SessionStatus,
    TaskContract,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.verifier_contracts import (
    expected_verifier_profile,
    persisted_contract_provenance,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator


def _session(contract: TaskContract) -> RuntimeSession:
    blueprint = WorkflowBlueprint(
        name="verifier-proof-test",
        nodes=(
            WorkflowNodeSpec(
                key="write",
                role="writer",
                gate_policy=BUILTIN_REQUIRED_GATE_POLICY,
                config={"task_contract": contract.model_dump(mode="json")},
            ),
        ),
    )
    return RuntimeSession(
        id="session-verifier-test",
        workflow_name=blueprint.name,
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        nodes={"write": NodeState(key="write")},
        status=SessionStatus.RUNNING,
        orchestration=SessionOrchestration.DECLARED,
    )


def _result(
    session: RuntimeSession,
    *,
    evaluator_ref: str,
    proof_status: VerifierProofStatus,
    artifact_refs: tuple[str, ...] = (),
    evidence_refs: tuple[str, ...] = (),
    artifact_evidence: ArtifactVerificationEvidence | None = None,
    semantic_check: SemanticCheckEvidence | None = None,
    semantic_invocations: tuple[SemanticInvocationEvidence, ...] = (),
    score: float | None = None,
) -> VerifierResult:
    provenance = persisted_contract_provenance(session=session, node_key="write")
    assert provenance is not None
    profile = expected_verifier_profile(evaluator_ref)
    assert profile is not None
    return VerifierResult(
        evaluator_ref=evaluator_ref,
        evaluator_profile_ref=profile[0],
        evaluator_profile_version=profile[1],
        evaluator_profile_digest=profile[2],
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=proof_status,
        score=score,
        artifact_refs=artifact_refs,
        evidence_refs=evidence_refs,
        artifact_evidence=artifact_evidence,
        semantic_check=semantic_check,
        semantic_invocations=semantic_invocations,
    )


def _outcome(
    session: RuntimeSession,
    evidence: tuple[VerifierResult, ...],
) -> ExecutionEpisodeOutcome:
    report = AgentReport(
        node_key="write",
        agent_id="writer",
        harness_id="test-harness",
        execution_id="execution-verifier-test",
        trace_id="trace-verifier-test",
        verifier_results=evidence,
    )
    return ExecutionEpisodeOutcome(
        session_id=session.id,
        node_key="write",
        execution_id="execution-verifier-test",
        trace_id="trace-verifier-test",
        harness_id="test-harness",
        report=report,
        verifier_evidence=evidence,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="write",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )


def _registry() -> GateRegistry:
    return GateRegistry(
        (VerifierFeedbackEvaluator(),),
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    )


@pytest.mark.asyncio
async def test_evaluator_without_admitted_evidence_does_not_claim_proof() -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    outcome = _outcome(session, ())

    result = await VerifierFeedbackEvaluator().evaluate(
        session,
        session.nodes["write"],
        outcome,
    )

    assert result is None


@pytest.mark.asyncio
async def test_exact_artifact_coverage_with_typed_facts_authorizes() -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    evidence = (
        _result(
            session,
            evaluator_ref="artifact.exists",
            proof_status=VerifierProofStatus.PROVEN,
            artifact_refs=("report.md",),
            evidence_refs=("report.md",),
            artifact_evidence=ArtifactVerificationEvidence(
                present_refs=("report.md",),
            ),
        ),
    )

    result = await _registry().to_gate_fn()(
        session,
        session.nodes["write"],
        _outcome(session, evidence),
    )

    assert result.verdict.value == "pass"
    assert result.consumed_verifier_evidence == evidence
    assert result.authorized_proposal_digest == result.proposal_digest


@pytest.mark.asyncio
async def test_missing_or_duplicate_verifier_coverage_is_not_proven() -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    proven = _result(
        session,
        evaluator_ref="artifact.exists",
        proof_status=VerifierProofStatus.PROVEN,
        artifact_refs=("report.md",),
        evidence_refs=("report.md",),
        artifact_evidence=ArtifactVerificationEvidence(
            present_refs=("report.md",),
        ),
    )

    missing = await _registry().to_gate_fn()(
        session,
        session.nodes["write"],
        _outcome(session, ()),
    )
    duplicate = await _registry().to_gate_fn()(
        session,
        session.nodes["write"],
        _outcome(session, (proven, proven)),
    )

    assert missing.verdict.value == "not_proven"
    assert missing.evaluator_results[-1].reason_code == "evaluator_returned_no_result"
    assert duplicate.verdict.value == "not_proven"
    assert duplicate.evaluator_results[-1].reason_code == "duplicate_verifier_result"


@pytest.mark.asyncio
async def test_forged_artifact_summary_cannot_override_typed_facts() -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    evidence = (
        _result(
            session,
            evaluator_ref="artifact.exists",
            proof_status=VerifierProofStatus.PROVEN,
            artifact_refs=("report.md",),
            evidence_refs=("report.md",),
            artifact_evidence=ArtifactVerificationEvidence(
                missing_refs=("report.md",),
            ),
        ),
    )

    result = await VerifierFeedbackEvaluator().evaluate(
        session,
        session.nodes["write"],
        _outcome(session, evidence),
    )

    assert result is not None
    assert result.verdict.value == "not_proven"
    assert result.reason_code == "artifact_evidence_conflict"


@pytest.mark.asyncio
async def test_failed_proof_requests_decision_but_degraded_proof_does_not() -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    missing_facts = ArtifactVerificationEvidence(missing_refs=("report.md",))
    failed = _result(
        session,
        evaluator_ref="artifact.exists",
        proof_status=VerifierProofStatus.FAILED,
        artifact_refs=("report.md",),
        artifact_evidence=missing_facts,
    )
    degraded = failed.model_copy(update={"proof_status": VerifierProofStatus.DEGRADED})

    failed_gate = await VerifierFeedbackEvaluator().evaluate(
        session,
        session.nodes["write"],
        _outcome(session, (failed,)),
    )
    degraded_gate = await VerifierFeedbackEvaluator().evaluate(
        session,
        session.nodes["write"],
        _outcome(session, (degraded,)),
    )

    assert failed_gate is not None
    assert failed_gate.verdict.value == "requires_decision"
    assert degraded_gate is not None
    assert degraded_gate.verdict.value == "not_proven"


@pytest.mark.asyncio
async def test_semantic_proof_requires_judge_score_agreement_and_invocation_provenance() -> None:
    check = SemanticRubricCheck(
        name="accuracy",
        description="Claims are accurate",
        min_score=0.8,
    )
    session = _session(
        TaskContract(
            quality_contract=GoalArtifactQualityContract(
                local_asset_refs_under_artifact_root=False,
                semantic_rubric=SemanticRubric(checks=(check,)),
            )
        )
    )
    invocation = SemanticInvocationEvidence(
        provider_id="test-provider",
        model_id="test-model",
        input_tokens=10,
        output_tokens=2,
        trace_id="trace-verifier-test",
        invocation_ordinal=1,
        phase=SemanticInvocationPhase.EVALUATE,
    )
    semantic = SemanticCheckEvidence(
        check_ref="accuracy",
        criterion=check.description,
        min_score=check.min_score,
        judge_passed=None,
    )
    evidence = (
        _result(
            session,
            evaluator_ref="artifact.semantic.accuracy",
            proof_status=VerifierProofStatus.PROVEN,
            score=0.9,
            semantic_check=semantic,
            semantic_invocations=(invocation,),
        ),
    )

    result = await VerifierFeedbackEvaluator().evaluate(
        session,
        session.nodes["write"],
        _outcome(session, evidence),
    )

    assert result is not None
    assert result.verdict.value == "not_proven"
    assert result.reason_code == "semantic_status_conflict"


@pytest.mark.asyncio
async def test_task_with_verification_obligation_rejects_noncanonical_gate_profile() -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    foreign = GateRegistry(
        (),
        profile_ref="test.foreign-profile",
        profile_version="1",
    )
    foreign_policy = session.workflow_blueprint.nodes[0].gate_policy.model_copy(
        update={
            "profile_ref": foreign.profile.ref,
            "profile_version": foreign.profile.version,
            "profile_digest": foreign.profile.digest,
        }
    )
    blueprint = session.workflow_blueprint.model_copy(
        update={
            "nodes": (
                session.workflow_blueprint.nodes[0].model_copy(
                    update={"gate_policy": foreign_policy}
                ),
            )
        }
    )
    session.workflow_blueprint = blueprint
    session.workflow_digest = workflow_blueprint_digest(blueprint)

    result = await foreign.to_gate_fn()(
        session,
        session.nodes["write"],
        _outcome(session, ()),
    )

    assert result.verdict.value == "not_proven"
    assert "required_verifier_gate_missing" in {
        item.reason_code for item in result.evaluator_results
    }
