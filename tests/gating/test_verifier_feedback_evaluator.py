"""Verifier proof coverage and provenance tests."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ArtifactVerificationEvidence,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    NodeAttempt,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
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
    verifier_occurrence_issue,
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
        runtime_format="node-execution-1",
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
    score: float | None = None,
) -> VerifierResult:
    provenance = persisted_contract_provenance(session=session, node_key="write")
    assert provenance is not None
    profile = expected_verifier_profile(evaluator_ref)
    assert profile is not None
    return VerifierResult(
        session_id=session.id,
        node_key="write",
        execution_id="execution-verifier-test",
        trace_id="trace-verifier-test",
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

    assert result.disposition.value == "authorize_proposal"
    assert {item.status.value for item in result.evaluator_results} == {"passed"}
    assert result.consumed_verifier_evidence == evidence
    assert result.authorized_proposal_digest == result.proposal_digest


@pytest.mark.asyncio
async def test_missing_or_duplicate_verifier_coverage_is_unverifiable() -> None:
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

    assert missing.evaluator_results[-1].status.value == "unverifiable"
    assert missing.evaluator_results[-1].reason_code == "evaluator_returned_no_result"
    assert duplicate.evaluator_results[-1].status.value == "unverifiable"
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
    assert result.status.value == "unverifiable"
    assert result.reason_code == "artifact_evidence_conflict"


@pytest.mark.asyncio
async def test_failed_proof_is_failed_delivery_but_degraded_proof_is_unverifiable() -> None:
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
    assert (failed_gate.category.value, failed_gate.status.value) == ("delivery", "failed")
    assert degraded_gate is not None
    assert degraded_gate.status.value == "unverifiable"


@pytest.mark.asyncio
async def test_model_review_evidence_has_no_proof_profile() -> None:
    # ADR-0015 D7: review is an MAS role; a judged result is never gate proof.
    session = _session(TaskContract(verifier_refs=("review.accuracy",)))
    provenance = persisted_contract_provenance(session=session, node_key="write")
    assert provenance is not None
    assert expected_verifier_profile("review.accuracy") is None
    evidence = (
        VerifierResult(
            evaluator_ref="review.accuracy",
            evaluator_profile_ref="hydramind.verifier.review",
            evaluator_profile_version="1",
            evaluator_profile_digest="sha256:" + "a" * 64,
            task_contract_ref=provenance.task_contract_ref,
            task_contract_digest=provenance.task_contract_digest,
            proof_status=VerifierProofStatus.PROVEN,
            score=0.9,
        ),
    )

    result = await VerifierFeedbackEvaluator().evaluate(
        session,
        session.nodes["write"],
        _outcome(session, evidence),
    )

    assert result is not None
    assert result.status.value == "unverifiable"
    assert result.reason_code == "verifier_profile_mismatch"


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

    assert result.disposition.value == "safety_halt"
    assert "required_verifier_gate_missing" in {
        item.reason_code for item in result.evaluator_results
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["session_id", "node_key", "execution_id", "trace_id"])
@pytest.mark.parametrize("value", [None, "", "foreign-occurrence"])
async def test_proof_from_missing_or_foreign_occurrence_is_unverifiable(field, value) -> None:
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    proof = _result(
        session,
        evaluator_ref="artifact.exists",
        proof_status=VerifierProofStatus.PROVEN,
        artifact_refs=("report.md",),
        evidence_refs=("report.md",),
        artifact_evidence=ArtifactVerificationEvidence(present_refs=("report.md",)),
    ).model_copy(update={field: value})

    result = await _registry().to_gate_fn()(
        session, session.nodes["write"], _outcome(session, (proof,)),
    )

    assert result.disposition.value == "safety_halt"
    fact = result.evaluator_results[-1]
    assert fact.status.value == "unverifiable"
    assert fact.reason_code == (
        "verifier_occurrence_binding_missing" if not value
        else "verifier_occurrence_binding_mismatch"
    )


@pytest.mark.parametrize("required", [False, True])
def test_missing_proof_obligation_applies_to_node_occurrence_not_child(required):
    session = _session(TaskContract(expected_artifacts=("report.md",) if required else ()))
    outcome = _outcome(session, ())
    session.nodes["write"].attempts.append(NodeAttempt(
        id=outcome.execution_id, node_key="write", harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id=outcome.trace_id,
    ))
    assert verifier_occurrence_issue(session, "write", outcome) == (
        "verifier_occurrence_evidence_missing" if required else None
    )
    child = outcome.model_copy(update={"execution_id": "child-occurrence"})
    assert verifier_occurrence_issue(session, "write", child) is None


def test_child_proof_if_supplied_must_match_its_own_occurrence():
    session = _session(TaskContract(expected_artifacts=("report.md",)))
    proof = _result(
        session, evaluator_ref="artifact.exists", proof_status=VerifierProofStatus.PROVEN,
    )
    child = _outcome(session, (proof,)).model_copy(update={"execution_id": "child-occurrence"})
    assert verifier_occurrence_issue(session, "write", child) == "verifier_occurrence_binding_mismatch"
