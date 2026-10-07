"""Deterministic verifier runners."""

from __future__ import annotations

import pytest

from hydramind.control import (
    AgentReport,
    RuntimeSession,
    TaskContract,
    VerifierProofStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import DecisionAction, SessionOrchestration
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.orchestration import TaskContractVerifierRunner


def _session(contract: TaskContract) -> RuntimeSession:
    blueprint = WorkflowBlueprint(
        name="verify",
        nodes=(
            WorkflowNodeSpec(
                key="write",
                role="writer",
                config=_node_config(contract),
            ),
        ),
    )
    return RuntimeSession(
        workflow_name="verify",
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        orchestration=SessionOrchestration.DECLARED,
    )


def _node_config(contract: TaskContract) -> dict[str, object]:
    return {"task_contract": contract.model_dump(mode="json")}


@pytest.mark.asyncio
async def test_task_contract_verifier_passes_existing_expected_artifacts(tmp_path) -> None:
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "summary.txt").write_text("ok", encoding="utf-8")
    runner = TaskContractVerifierRunner(tmp_path)
    report = AgentReport(node_key="write", agent_id="writer", output={"done": True})
    contract = TaskContract(expected_artifacts=("reports/summary.txt",))

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=report,
    )

    assert verified.output == {"done": True}
    assert verified.verifier_results[0].evaluator_ref == "artifact.exists"
    assert verified.verifier_results[0].proof_status is VerifierProofStatus.PROVEN
    assert verified.verifier_results[0].evidence_refs == ("reports/summary.txt",)
    assert verified.feedback == ()


@pytest.mark.asyncio
async def test_task_contract_verifier_feedback_for_missing_artifacts(tmp_path) -> None:
    runner = TaskContractVerifierRunner(tmp_path)
    report = AgentReport(node_key="write", agent_id="writer")
    contract = TaskContract(expected_artifacts=("reports/missing.txt",))

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=report,
    )

    result = verified.verifier_results[0]
    assert result.proof_status is VerifierProofStatus.FAILED
    assert result.artifact_evidence is not None
    assert result.artifact_evidence.missing_refs == ("reports/missing.txt",)
    feedback = verified.feedback[0]
    assert feedback.source == "verifier.artifact_exists"
    assert feedback.target_node_key == "write"
    assert feedback.suggested_action is DecisionAction.REVISE
    assert "missing expected artifact" in feedback.message


@pytest.mark.asyncio
async def test_task_contract_verifier_rejects_path_escape(tmp_path) -> None:
    runner = TaskContractVerifierRunner(tmp_path)
    contract = TaskContract(expected_artifacts=("../escape.txt",))

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=AgentReport(node_key="write", agent_id="writer"),
    )

    result = verified.verifier_results[0]
    assert result.proof_status is VerifierProofStatus.FAILED
    assert result.artifact_evidence is not None
    assert result.artifact_evidence.invalid_refs == ("../escape.txt",)
    assert verified.feedback[0].evidence_refs == ("../escape.txt",)
