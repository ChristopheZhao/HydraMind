"""S1 truth-surface tests for read-only live acceptance assessment.

No test in this module is live evidence. Concrete objects exercise structural
validation without network, Harness execution, tool effects, or Control commits.
"""

from __future__ import annotations

import inspect

import pytest

from hydramind.control import (
    AgentReport,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.governance import (
    AcceptanceClass,
    LiveAcceptanceProofStatus,
    LiveAcceptanceTask,
    has_provider_credentials,
    run_live_acceptance,
)
from hydramind.governance.live_acceptance import PROVIDER_CREDENTIAL_KEYS
from hydramind.harness import OpenAICompatibleProvider
from hydramind.harness.routing import ModelRouter
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeOutcome,
    ExecutionEpisodeRequest,
    FailureCategory,
    HydraMindExecutionHarness,
    ModelInvocationEvidence,
)
from hydramind.testing import MockProvider


def _task() -> LiveAcceptanceTask:
    return LiveAcceptanceTask(
        task_id="fixed-task-1",
        task_description="reply with OK",
        acceptance_class=AcceptanceClass.LIVE_AGENT,
    )


def _empty_env() -> dict[str, str]:
    return {key: "" for key in PROVIDER_CREDENTIAL_KEYS}


def _live_env() -> dict[str, str]:
    return {
        "DEEPSEEK_API_KEY": "test-placeholder",
        "GLM_API_KEY": "test-placeholder",
        "HYDRAMIND_DEFAULT_PROVIDER": "deepseek",
        "HYDRAMIND_DEFAULT_MODEL": "deepseek-chat",
    }


class _UnusedNodeInvoker:
    async def invoke(self, **_: object) -> AgentReport:
        raise AssertionError("live acceptance observation must not execute the Harness")


def _harness() -> HydraMindExecutionHarness:
    return HydraMindExecutionHarness(node_invoker=_UnusedNodeInvoker())  # type: ignore[arg-type]


class _CustomHarness(HydraMindExecutionHarness):
    pass


def _episode_outcome(
    *,
    verifier_evidence: tuple[VerifierResult, ...] | None = None,
    trace_event_refs: tuple[str, ...] = ("trace-fixed-task-1:episode",),
) -> ExecutionEpisodeOutcome:
    evidence = (
        VerifierResult(
            evaluator_ref="fixed-evaluator",
            evaluator_profile_ref="test.fixed-evaluator",
            evaluator_profile_version="1",
            evaluator_profile_digest="sha256:" + "1" * 64,
            task_contract_ref="workflow://acceptance/fixed-task-1/task-contract",
            task_contract_digest="sha256:" + "2" * 64,
            proof_status=VerifierProofStatus.PROVEN,
            evidence_refs=("evidence://fixed/evaluator",),
        ),
    ) if verifier_evidence is None else verifier_evidence
    return ExecutionEpisodeOutcome(
        session_id="acceptance-session",
        node_key="fixed-task-1",
        execution_id="exec-1",
        trace_id="trace-fixed-task-1",
        harness_id=HydraMindExecutionHarness.name,
        report=AgentReport(
            node_key="fixed-task-1",
            agent_id="executor",
            execution_id="exec-1",
            trace_id="trace-fixed-task-1",
            harness_id=HydraMindExecutionHarness.name,
            output={"text": "OK"},
            verifier_results=evidence,
        ),
        failure=FailureCategory.NONE,
        final_result="OK",
        model_invocations=(
            ModelInvocationEvidence(
                model_id="glm-5.1",
                input_tokens=5,
                output_tokens=1,
            ),
        ),
        verifier_evidence=evidence,
        trace_event_refs=trace_event_refs,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="fixed-task-1",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )


def _request() -> ExecutionEpisodeRequest:
    blueprint = WorkflowBlueprint(
        name="acceptance",
        nodes=(WorkflowNodeSpec(key="fixed-task-1", role="executor"),),
    )
    return ExecutionEpisodeRequest(
        session=RuntimeSession(
            id="acceptance-session",
            workflow_name="acceptance",
            workflow_blueprint=blueprint,
            workflow_digest=workflow_blueprint_digest(blueprint),
            nodes={"fixed-task-1": NodeState(key="fixed-task-1")},
            orchestration=SessionOrchestration.DECLARED,
        ),
        node_key="fixed-task-1",
        agent_role="executor",
        node_config={},
        execution_id="exec-1",
        trace_id="trace-fixed-task-1",
    )


def _provider(*, injected_transport: bool = False) -> OpenAICompatibleProvider:
    async def _transport(*_: object) -> dict[str, object]:
        raise AssertionError("acceptance observer must not call the provider directly")

    return OpenAICompatibleProvider(
        router=ModelRouter.from_env(_live_env()),
        transport=_transport if injected_transport else None,
    )


def test_live_api_has_no_invoker_or_caller_identity_labels() -> None:
    parameters = inspect.signature(run_live_acceptance).parameters
    assert "invoker" not in parameters
    assert "provider" in parameters and parameters["provider"].annotation != "str"
    assert "harness_name" not in parameters
    assert "harness_id" not in parameters
    assert "evaluator_profile" not in parameters


def test_has_provider_credentials_is_only_a_preflight_signal() -> None:
    assert has_provider_credentials(_empty_env()) is False
    assert has_provider_credentials(_live_env()) is True


@pytest.mark.asyncio
async def test_without_credentials_is_not_proven_and_does_not_run_harness() -> None:
    outcome = await run_live_acceptance(_task(), env=_empty_env())
    assert outcome.ran is False
    assert outcome.report is None
    assert outcome.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert "no credentials" in outcome.reason


@pytest.mark.asyncio
async def test_credentials_without_episode_and_evaluator_are_not_proven() -> None:
    outcome = await run_live_acceptance(_task(), env=_live_env())
    assert outcome.ran is False
    assert outcome.report is None
    assert outcome.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert "ExecutionEpisodeOutcome" in outcome.reason


@pytest.mark.asyncio
async def test_replay_provider_cannot_generate_live_success() -> None:
    outcome = await run_live_acceptance(
        _task(),
        provider=MockProvider(),
        harness=_harness(),
        request=_request(),
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert outcome.report is None
    assert outcome.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert "replay" in outcome.reason


@pytest.mark.asyncio
async def test_custom_harness_cannot_generate_live_success() -> None:
    outcome = await run_live_acceptance(
        _task(),
        provider=_provider(),
        harness=_CustomHarness(node_invoker=_UnusedNodeInvoker()),  # type: ignore[arg-type]
        request=_request(),
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert outcome.report is None
    assert "only the default HydraMindExecutionHarness" in outcome.reason


@pytest.mark.asyncio
async def test_injected_provider_transport_is_not_live_evidence() -> None:
    outcome = await run_live_acceptance(
        _task(),
        provider=_provider(injected_transport=True),
        harness=_harness(),
        request=_request(),
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert outcome.report is None
    assert "unknown" in outcome.reason


@pytest.mark.asyncio
async def test_missing_typed_evaluator_is_not_proven() -> None:
    outcome = await run_live_acceptance(
        _task(),
        provider=_provider(),
        harness=_harness(),
        request=_request(),
        outcome=_episode_outcome(verifier_evidence=()),
        env=_live_env(),
    )
    assert outcome.report is None
    assert "typed evaluator evidence" in outcome.reason


@pytest.mark.asyncio
async def test_missing_trace_reference_is_not_proven() -> None:
    outcome = await run_live_acceptance(
        _task(),
        provider=_provider(),
        harness=_harness(),
        request=_request(),
        outcome=_episode_outcome(trace_event_refs=()),
        env=_live_env(),
    )
    assert outcome.report is None
    assert "trace evidence" in outcome.reason


@pytest.mark.asyncio
async def test_structurally_complete_episode_stays_not_proven_without_runtime_binding() -> None:
    outcome = await run_live_acceptance(
        _task(),
        provider=_provider(),
        harness=_harness(),
        request=_request(),
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert outcome.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert outcome.report is None
    assert "provenance binding" in outcome.reason
