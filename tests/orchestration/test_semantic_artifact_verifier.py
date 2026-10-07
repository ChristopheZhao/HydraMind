"""SemanticArtifactVerifierRunner — opt-in LLM-as-judge rubric runner."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from hydramind.control import (
    AgentReport,
    ArtifactVerificationEvidence,
    GoalArtifactQualityContract,
    RuntimeSession,
    SemanticRubric,
    SemanticRubricCheck,
    TaskContract,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import DecisionAction, SessionOrchestration
from hydramind.control.verifier_contracts import (
    expected_verifier_profile,
    persisted_contract_provenance,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.harness.base import (
    InvocationResult,
    Message,
    ModelHint,
    StopReason,
    ToolSpec,
    Usage,
)
from hydramind.harness.provider import ModelProvider
from hydramind.orchestration import (
    ArtifactContainmentVerifierRunner,
    CompositeVerifierRunner,
    SemanticArtifactVerifierRunner,
    TaskContractVerifierRunner,
)

# --- test helpers -----------------------------------------------------------


class RecordingMockHarness(ModelProvider):
    """Minimal ModelProvider used to script ``complete`` returns + raises.

    Each entry in ``scripted`` is either a string (returned as
    ``InvocationResult.content``) or an exception (raised from ``complete``).
    """

    name = "recording-mock"

    def __init__(self, scripted: Iterable[Any] | None = None) -> None:
        self._scripted: deque[Any] = deque(scripted or ())
        self.invocations: list[dict[str, Any]] = []

    def queue(self, *items: Any) -> None:
        self._scripted.extend(items)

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
        self.invocations.append(
            {
                "messages": list(messages),
                "tools": list(tools or ()),
                "system": system,
                "role": role,
                "model_hint": model_hint,
                "max_tokens": max_tokens,
            }
        )
        if not self._scripted:
            raise RuntimeError("RecordingMockHarness: no scripted response left")
        item = self._scripted.popleft()
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return InvocationResult(
                content=item,
                stop_reason=StopReason.END_TURN,
                usage=Usage(),
                model_id="recording-mock",
                provider_id=self.name,
            )
        if isinstance(item, InvocationResult):
            return item
        raise TypeError(f"unsupported scripted entry: {type(item)!r}")

    def resolve_model(
        self,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
    ) -> str:
        del role, model_hint
        return "recording-mock"

    def context_limit(self, role: str | None = None) -> int:
        del role
        return 200_000


def _session(contract: TaskContract) -> RuntimeSession:
    blueprint = WorkflowBlueprint(
        name="semantic-judge",
        nodes=(
            WorkflowNodeSpec(
                key="write",
                role="writer",
                config=_node_config(contract),
            ),
        ),
    )
    return RuntimeSession(
        workflow_name="semantic-judge",
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        orchestration=SessionOrchestration.DECLARED,
    )


def _report() -> AgentReport:
    return AgentReport(
        node_key="write",
        agent_id="writer",
        trace_id="trace-semantic-test",
    )


def _node_config(contract: TaskContract) -> dict[str, object]:
    return {"task_contract": contract.model_dump(mode="json")}


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _two_check_rubric() -> SemanticRubric:
    return SemanticRubric(
        checks=(
            SemanticRubricCheck(
                name="technical_depth",
                description="post explains its core idea with depth",
                min_score=0.6,
            ),
            SemanticRubricCheck(
                name="source_grounding",
                description="claims are backed by citations",
                min_score=0.5,
            ),
        )
    )


def _passing_judge_response() -> str:
    return json.dumps(
        {
            "checks": [
                {
                    "name": "technical_depth",
                    "score": 0.82,
                    "passed": True,
                    "comment": "deep dive on architecture",
                },
                {
                    "name": "source_grounding",
                    "score": 0.71,
                    "passed": True,
                    "comment": "multiple citations",
                },
            ],
            "overall_summary": "solid post",
        }
    )


# --- tests ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skips_when_quality_contract_absent(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "hello")
    harness = RecordingMockHarness()
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(expected_artifacts=("blog.md",))

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert verified.verifier_results == ()
    assert verified.feedback == ()
    assert harness.invocations == []


@pytest.mark.asyncio
async def test_skips_when_semantic_rubric_is_none(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "hello")
    harness = RecordingMockHarness()
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(min_length=1),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert verified.verifier_results == ()
    assert verified.feedback == ()
    assert harness.invocations == []


@pytest.mark.asyncio
async def test_skips_when_rubric_disabled(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "hello")
    harness = RecordingMockHarness()
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    rubric = SemanticRubric(
        checks=(SemanticRubricCheck(name="depth"),),
        enabled=False,
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(semantic_rubric=rubric),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert verified.verifier_results == ()
    assert verified.feedback == ()
    assert harness.invocations == []


@pytest.mark.asyncio
async def test_skips_when_rubric_has_no_checks(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "hello")
    harness = RecordingMockHarness()
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    rubric = SemanticRubric(checks=(), enabled=True)
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(semantic_rubric=rubric),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert verified.verifier_results == ()
    assert verified.feedback == ()
    assert harness.invocations == []


@pytest.mark.asyncio
async def test_missing_artifact_emits_not_proven_without_model_call(tmp_path: Path) -> None:
    harness = RecordingMockHarness()
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    rubric = SemanticRubric(checks=(SemanticRubricCheck(name="depth"),))
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(semantic_rubric=rubric),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert len(verified.verifier_results) == 1
    assert (
        verified.verifier_results[0].evaluator_ref
        == "artifact.semantic_rubric"
    )
    assert (
        verified.verifier_results[0].proof_status
        is VerifierProofStatus.NOT_PROVEN
    )
    assert verified.feedback[0].message == "semantic_artifact_missing"
    assert harness.invocations == []


@pytest.mark.asyncio
async def test_pass_case_emits_results_no_feedback(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "a clear and well-cited blog body")
    harness = RecordingMockHarness(scripted=[_passing_judge_response()])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    rubric = _two_check_rubric()
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(semantic_rubric=rubric),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    names = [r.evaluator_ref for r in verified.verifier_results]
    assert names == [
        "artifact.semantic.technical_depth",
        "artifact.semantic.source_grounding",
    ]
    assert all(
        r.proof_status is VerifierProofStatus.PROVEN
        for r in verified.verifier_results
    )
    assert verified.verifier_results[0].score == 0.82
    assert verified.verifier_results[1].score == 0.71
    assert verified.feedback == ()
    assert len(harness.invocations) == 1
    assert harness.invocations[0]["role"] == "verifier"
    assert harness.invocations[0]["system"].startswith("You are an opt-in JSON-only")


@pytest.mark.asyncio
async def test_fail_case_emits_revise_feedback(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "thin body")
    response = json.dumps(
        {
            "checks": [
                {
                    "name": "technical_depth",
                    "score": 0.85,
                    "passed": True,
                    "comment": "ok",
                },
                {
                    "name": "source_grounding",
                    "score": 0.30,
                    "passed": False,
                    "comment": "no citations",
                },
            ],
            "overall_summary": "weak grounding",
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    by_name = {r.evaluator_ref: r for r in verified.verifier_results}
    assert (
        by_name["artifact.semantic.technical_depth"].proof_status
        is VerifierProofStatus.PROVEN
    )
    failed = by_name["artifact.semantic.source_grounding"]
    assert failed.proof_status is VerifierProofStatus.FAILED
    assert failed.score == 0.30
    assert failed.semantic_check is not None
    assert failed.semantic_check.min_score == 0.5
    assert failed.semantic_check.comment == "no citations"

    assert len(verified.feedback) == 1
    fb = verified.feedback[0]
    assert fb.source == "verifier.semantic_rubric"
    assert fb.severity == "error"
    assert fb.suggested_action is DecisionAction.REVISE
    assert fb.target_node_key == "write"
    assert "source_grounding" in fb.message


@pytest.mark.asyncio
async def test_missing_check_in_response_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "ok body")
    response = json.dumps(
        {
            "checks": [
                {
                    "name": "technical_depth",
                    "score": 0.9,
                    "passed": True,
                    "comment": "ok",
                }
            ],
            "overall_summary": "partial",
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    by_name = {r.evaluator_ref: r for r in verified.verifier_results}
    missing = by_name["artifact.semantic.source_grounding"]
    assert missing.proof_status is VerifierProofStatus.NOT_PROVEN
    assert missing.semantic_check is not None
    assert missing.semantic_check.judge_passed is None
    assert (
        by_name["artifact.semantic.technical_depth"].proof_status
        is VerifierProofStatus.PROVEN
    )
    assert any("missing from judge response" in fb.message for fb in verified.feedback)


@pytest.mark.asyncio
async def test_check_mapping_response_is_accepted(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "ok body")
    response = json.dumps(
        {
            "checks": {
                "technical_depth": {
                    "score": 0.9,
                    "passed": True,
                    "comment": "deep",
                },
                "source_grounding": {
                    "score": 0.8,
                    "passed": True,
                    "comment": "grounded",
                },
            },
            "overall_summary": "solid",
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert all(
        result.proof_status is VerifierProofStatus.PROVEN
        for result in verified.verifier_results
    )
    assert verified.feedback == ()


@pytest.mark.asyncio
async def test_top_level_check_mapping_response_is_accepted(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "ok body")
    response = json.dumps(
        {
            "technical_depth": {
                "score": 0.91,
                "passed": True,
                "comment": "deep",
            },
            "source_grounding": {
                "score": 0.82,
                "passed": True,
                "comment": "grounded",
            },
            "overall_summary": "solid",
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    by_name = {result.evaluator_ref: result for result in verified.verifier_results}
    assert by_name["artifact.semantic.technical_depth"].score == 0.91
    assert by_name["artifact.semantic.source_grounding"].score == 0.82
    assert verified.feedback == ()


@pytest.mark.asyncio
async def test_harness_error_degrades_gracefully(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "body")
    harness = RecordingMockHarness(scripted=[RuntimeError("boom")])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    results_by_name = {r.evaluator_ref: r for r in verified.verifier_results}
    degraded = results_by_name["artifact.semantic_rubric"]
    assert degraded.proof_status is VerifierProofStatus.DEGRADED
    # No per-check results — we never parsed a response.
    assert "artifact.semantic.technical_depth" not in results_by_name
    assert len(verified.feedback) == 1
    fb = verified.feedback[0]
    assert fb.source == "verifier.semantic_rubric"
    assert "RuntimeError" in fb.message
    assert "boom" in fb.message
    assert fb.suggested_action is None


@pytest.mark.asyncio
async def test_code_fence_wrapped_json_parses(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "body")
    wrapped = (
        "Here is the judgment:\n\n"
        "```json\n"
        + _passing_judge_response()
        + "\n```\n"
    )
    harness = RecordingMockHarness(scripted=[wrapped])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    names = [r.evaluator_ref for r in verified.verifier_results]
    assert names == [
        "artifact.semantic.technical_depth",
        "artifact.semantic.source_grounding",
    ]
    assert all(
        r.proof_status is VerifierProofStatus.PROVEN
        for r in verified.verifier_results
    )
    assert verified.feedback == ()
    # One bounded repair — only one harness call.
    assert len(harness.invocations) == 1


@pytest.mark.asyncio
async def test_non_json_response_uses_one_json_repair(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "body")
    harness = RecordingMockHarness(
        scripted=[
            "technical_depth looks strong; source_grounding is cited.",
            _passing_judge_response(),
        ]
    )
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert len(harness.invocations) == 2
    assert harness.invocations[1]["system"].startswith(
        "You repair rubric judge output"
    )
    assert harness.invocations[1]["max_tokens"] == 512
    assert all(
        result.proof_status is VerifierProofStatus.PROVEN
        for result in verified.verifier_results
    )
    assert [item.invocation_ordinal for item in verified.verifier_results[0].semantic_invocations] == [1, 2]
    assert verified.feedback == ()


@pytest.mark.asyncio
async def test_json_repair_failure_degrades_gracefully(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "body")
    harness = RecordingMockHarness(scripted=["not json", "still not json"])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert len(harness.invocations) == 2
    result = verified.verifier_results[0]
    assert result.evaluator_ref == "artifact.semantic_rubric"
    assert result.proof_status is VerifierProofStatus.DEGRADED
    assert [item.invocation_ordinal for item in result.semantic_invocations] == [1, 2]
    assert "semantic JSON repair failed" in verified.feedback[0].message


@pytest.mark.asyncio
async def test_deterministic_failure_short_circuits_semantic(tmp_path: Path) -> None:
    _write(tmp_path / "blog.md", "body")
    harness = RecordingMockHarness()  # MUST NOT be invoked
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            min_length=10_000,
            semantic_rubric=_two_check_rubric(),
        ),
    )
    session = _session(contract)
    provenance = persisted_contract_provenance(session=session, node_key="write")
    profile = expected_verifier_profile("artifact.local_assets_contained")
    assert provenance is not None
    assert profile is not None
    failed_containment = VerifierResult(
        evaluator_ref="artifact.local_assets_contained",
        evaluator_profile_ref=profile[0],
        evaluator_profile_version=profile[1],
        evaluator_profile_digest=profile[2],
        task_contract_ref=provenance.task_contract_ref,
        task_contract_digest=provenance.task_contract_digest,
        quality_contract_ref=provenance.quality_contract_ref,
        quality_contract_digest=provenance.quality_contract_digest,
        proof_status=VerifierProofStatus.FAILED,
        artifact_refs=("blog.md",),
        artifact_evidence=ArtifactVerificationEvidence(
            invalid_refs=("../outside.png",),
        ),
    )
    seeded = AgentReport(
        node_key="write",
        agent_id="writer",
        verifier_results=(failed_containment,),
    )

    verified = await runner.verify(
        session=session,
        node_config=_node_config(contract),
        report=seeded,
    )

    assert harness.invocations == []
    skipped = verified.verifier_results[-1]
    assert skipped.evaluator_ref == "artifact.semantic_rubric"
    assert skipped.proof_status is VerifierProofStatus.NOT_PROVEN
    # Skipped path emits no extra feedback (deterministic feedback owns repair).
    assert verified.feedback == ()


@pytest.mark.asyncio
async def test_composite_ordering_respects_short_circuit(tmp_path: Path) -> None:
    # Deterministic-first contract is now enforced by the surviving boundary
    # safety verifier (artifact-root containment), not a rule quality runner:
    # the agent semantic judge skips when a safety check has already failed.
    quality = GoalArtifactQualityContract(semantic_rubric=_two_check_rubric())
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=quality,
    )

    # 1) Artifact missing → no semantic call (no harness response queued).
    harness_missing = RecordingMockHarness()
    composite_missing = CompositeVerifierRunner(
        runners=(
            TaskContractVerifierRunner(tmp_path),
            ArtifactContainmentVerifierRunner(tmp_path),
            SemanticArtifactVerifierRunner(
                provider=harness_missing, artifact_root=tmp_path
            ),
        )
    )
    out_missing = await composite_missing.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )
    assert harness_missing.invocations == []
    missing_semantic = [
        item
        for item in out_missing.verifier_results
        if item.evaluator_ref == "artifact.semantic_rubric"
    ]
    assert len(missing_semantic) == 1
    assert missing_semantic[0].proof_status is VerifierProofStatus.NOT_PROVEN

    # 2) Artifact present but a containment safety failure (path-escaping local
    #    asset) → no semantic call; the judge is skipped deterministically.
    _write(tmp_path / "blog.md", "![escape](../../outside.png)")
    harness_det_fail = RecordingMockHarness()
    composite_det_fail = CompositeVerifierRunner(
        runners=(
            TaskContractVerifierRunner(tmp_path),
            ArtifactContainmentVerifierRunner(tmp_path),
            SemanticArtifactVerifierRunner(
                provider=harness_det_fail, artifact_root=tmp_path
            ),
        )
    )
    out_det_fail = await composite_det_fail.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )
    assert harness_det_fail.invocations == []
    skipped = [
        r for r in out_det_fail.verifier_results
        if r.evaluator_ref == "artifact.semantic_rubric"
    ]
    assert len(skipped) == 1
    assert skipped[0].proof_status is VerifierProofStatus.NOT_PROVEN

    # 3) Empty rubric → no semantic call even with everything else green.
    _write(tmp_path / "blog.md", "a clean body with no local image refs")
    harness_no_rubric = RecordingMockHarness()
    contract_empty_rubric = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=SemanticRubric(checks=()),
        ),
    )
    composite_empty = CompositeVerifierRunner(
        runners=(
            TaskContractVerifierRunner(tmp_path),
            ArtifactContainmentVerifierRunner(tmp_path),
            SemanticArtifactVerifierRunner(
                provider=harness_no_rubric, artifact_root=tmp_path
            ),
        )
    )
    out_empty = await composite_empty.verify(
        session=_session(contract_empty_rubric),
        node_config=_node_config(contract_empty_rubric),
        report=_report(),
    )
    assert harness_no_rubric.invocations == []
    assert all(
        not r.evaluator_ref.startswith("artifact.semantic")
        for r in out_empty.verifier_results
    )

    # 4) Everything green → semantic runs exactly once.
    _write(tmp_path / "blog.md", "a clean body with no local image refs")
    harness_ok = RecordingMockHarness(scripted=[_passing_judge_response()])
    composite_ok = CompositeVerifierRunner(
        runners=(
            TaskContractVerifierRunner(tmp_path),
            ArtifactContainmentVerifierRunner(tmp_path),
            SemanticArtifactVerifierRunner(
                provider=harness_ok, artifact_root=tmp_path
            ),
        )
    )
    out_ok = await composite_ok.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )
    assert len(harness_ok.invocations) == 1
    names = {r.evaluator_ref for r in out_ok.verifier_results}
    assert "artifact.semantic.technical_depth" in names
    assert "artifact.semantic.source_grounding" in names


@pytest.mark.asyncio
async def test_score_below_min_and_judge_passed_mismatch_is_not_proven(
    tmp_path: Path,
) -> None:

    _write(tmp_path / "blog.md", "body")
    response = json.dumps(
        {
            "checks": [
                {
                    "name": "technical_depth",
                    "score": 0.1,
                    "passed": True,
                    "comment": "judge says yes but score very low",
                },
                {
                    "name": "source_grounding",
                    "score": 0.9,
                    "passed": True,
                    "comment": "all good",
                },
            ]
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    by_name = {r.evaluator_ref: r for r in verified.verifier_results}
    failed = by_name["artifact.semantic.technical_depth"]
    assert failed.proof_status is VerifierProofStatus.NOT_PROVEN
    assert failed.score == 0.1
    assert failed.semantic_check is not None
    assert failed.semantic_check.score_judge_mismatch is True
    assert failed.semantic_check.judge_passed is True
    # FeedbackRecord must be emitted with severity=error.
    fbs = [fb for fb in verified.feedback if "technical_depth" in fb.message]
    assert len(fbs) == 1
    assert fbs[0].severity == "error"
    assert fbs[0].suggested_action is DecisionAction.REVISE
    # The other check passes (score >= min) and records no mismatch.
    ok = by_name["artifact.semantic.source_grounding"]
    assert ok.proof_status is VerifierProofStatus.PROVEN
    assert ok.semantic_check is not None
    assert ok.semantic_check.score_judge_mismatch is False


@pytest.mark.asyncio
async def test_score_above_min_and_judge_failed_mismatch_is_not_proven(
    tmp_path: Path,
) -> None:

    _write(tmp_path / "blog.md", "body")
    response = json.dumps(
        {
            "checks": [
                {
                    "name": "technical_depth",
                    "score": 0.9,
                    "passed": False,
                    "comment": "judge says no but score very high",
                },
                {
                    "name": "source_grounding",
                    "score": 0.8,
                    "passed": True,
                    "comment": "all good",
                },
            ]
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    by_name = {r.evaluator_ref: r for r in verified.verifier_results}
    passed = by_name["artifact.semantic.technical_depth"]
    assert passed.proof_status is VerifierProofStatus.NOT_PROVEN
    assert passed.score == 0.9
    assert passed.semantic_check is not None
    assert passed.semantic_check.score_judge_mismatch is True
    assert passed.semantic_check.judge_passed is False
    assert any("technical_depth" in item.message for item in verified.feedback)


@pytest.mark.asyncio
async def test_no_score_is_not_proven_even_when_judge_bool_is_true(
    tmp_path: Path,
) -> None:

    _write(tmp_path / "blog.md", "body")
    response = json.dumps(
        {
            "checks": [
                {
                    "name": "technical_depth",
                    "passed": True,
                    "comment": "no score but judge says ok",
                },
                {
                    "name": "source_grounding",
                    "passed": True,
                    "comment": "ok",
                },
            ]
        }
    )
    harness = RecordingMockHarness(scripted=[response])
    runner = SemanticArtifactVerifierRunner(
        provider=harness, artifact_root=tmp_path
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    verified = await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    by_name = {r.evaluator_ref: r for r in verified.verifier_results}
    item = by_name["artifact.semantic.technical_depth"]
    assert item.proof_status is VerifierProofStatus.NOT_PROVEN
    assert item.score is None
    assert item.semantic_check is not None
    assert item.semantic_check.score_judge_mismatch is False
    assert item.semantic_check.judge_passed is True


@pytest.mark.asyncio
async def test_long_artifact_is_truncated(tmp_path: Path) -> None:
    big_text = "X" * 50_000
    _write(tmp_path / "blog.md", big_text)
    harness = RecordingMockHarness(scripted=[_passing_judge_response()])
    runner = SemanticArtifactVerifierRunner(
        provider=harness,
        artifact_root=tmp_path,
        max_chars_per_artifact=1_000,
    )
    contract = TaskContract(
        expected_artifacts=("blog.md",),
        quality_contract=GoalArtifactQualityContract(
            semantic_rubric=_two_check_rubric()
        ),
    )

    await runner.verify(
        session=_session(contract),
        node_config=_node_config(contract),
        report=_report(),
    )

    assert len(harness.invocations) == 1
    prompt = harness.invocations[0]["messages"][0].content
    assert "… [truncated]" in prompt
    # Prompt body must reflect the truncated artifact, not the full 50k chars.
    assert prompt.count("X") <= 1_500
