"""S1 truth-surface tests for read-only live acceptance assessment.

No test in this module is live evidence. Concrete objects exercise structural
validation without network, Harness execution, tool effects, or Control commits.
"""

from __future__ import annotations

import inspect

import pytest

from hydramind.control import (
    AgentReport,
    ProposedStateTransition,
    ProposedTransitionKind,
    VerifierProofStatus,
    VerifierResult,
)
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    FailureCategory,
    ModelInvocationEvidence,
)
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
    HydraMindExecutionHarness,
)
from hydramind.orchestration.node_episode import NodeEpisodeBinding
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


class _UnusedProvider(MockProvider):
    async def complete(self, *args: object, **kwargs: object):
        raise AssertionError("live acceptance observation must not invoke the model")


def _harness() -> HydraMindExecutionHarness:
    return HydraMindExecutionHarness(provider=_UnusedProvider())


class _CustomHarness(HydraMindExecutionHarness):
    pass


def _episode_outcome(
    *,
    verifier_evidence: tuple[VerifierResult, ...] | None = None,
    trace_event_refs: tuple[str, ...] = ("trace-fixed-task-1:episode",),
) -> ExecutionEpisodeOutcome:
    evidence = (
        VerifierResult(
            session_id="acceptance-session",
            node_key="fixed-task-1",
            execution_id="exec-1",
            trace_id="trace-fixed-task-1",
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


def _request() -> NodeEpisodeBinding:
    return NodeEpisodeBinding(
        session_id="acceptance-session",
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
        harness=_CustomHarness(provider=_UnusedProvider()),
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


def _mas_task() -> LiveAcceptanceTask:
    return LiveAcceptanceTask(
        task_id="fixed-task-1",
        task_description="reply with OK through a subagent DAG",
        acceptance_class=AcceptanceClass.LIVE_MAS,
    )


@pytest.mark.asyncio
async def test_live_mas_rejects_retired_team_or_non_subagent_config() -> None:
    retired_request = NodeEpisodeBinding(
        session_id="acceptance-session",
        node_key="fixed-task-1",
        agent_role="executor",
        node_config={"execution_mode": "team", "mas_team": {"id": "legacy"}},
        execution_id="exec-1",
        trace_id="trace-fixed-task-1",
    )
    retired = await run_live_acceptance(
        _mas_task(),
        provider=_provider(),
        harness=_harness(),
        request=retired_request,
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert retired.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert "subagent DAG episode" in retired.reason

    direct = await run_live_acceptance(
        _mas_task(),
        provider=_provider(),
        harness=_harness(),
        request=_request(),
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert direct.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert "subagent DAG episode" in direct.reason


@pytest.mark.asyncio
async def test_live_mas_accepts_post_m3_subagent_structure_and_keeps_s1_provenance_gate() -> None:
    subagent_request = NodeEpisodeBinding(
        session_id="acceptance-session",
        node_key="fixed-task-1",
        agent_role="executor",
        node_config={
            "execution_mode": "subagent",
            "mas_agent": {"id": "worker-1", "role": "executor", "tools": []},
        },
        execution_id="exec-1",
        trace_id="trace-fixed-task-1",
    )
    outcome = await run_live_acceptance(
        _mas_task(),
        provider=_provider(),
        harness=_harness(),
        request=subagent_request,
        outcome=_episode_outcome(),
        env=_live_env(),
    )
    assert outcome.ran is True
    assert outcome.proof_status is LiveAcceptanceProofStatus.NOT_PROVEN
    assert outcome.report is None
    assert "provenance binding" in outcome.reason
