"""Gate policy, evaluator-contract, and aggregation authority tests."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from pydantic import ValidationError

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    Gate,
    GateDisposition,
    GateEvaluatorResult,
    GatePolicyMode,
    GateResult,
    GateVerdict,
    NodeGatePolicy,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_contracts import gate_profile_digest
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import GateContract, GateRegistry, GateSeverity


def _policy_for(registry: GateRegistry) -> NodeGatePolicy:
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )


def _session(policy: NodeGatePolicy | None) -> RuntimeSession:
    blueprint = WorkflowBlueprint(
        name="gate-contract-test",
        nodes=(WorkflowNodeSpec(key="node", role="test", gate_policy=policy),),
    )
    return RuntimeSession(
        id="session-gate-test",
        workflow_name=blueprint.name,
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        nodes={"node": NodeState(key="node")},
        status=SessionStatus.RUNNING,
        orchestration=SessionOrchestration.DECLARED,
    )


def _outcome(*, verifier_evidence: tuple = ()) -> ExecutionEpisodeOutcome:
    report = AgentReport(
        node_key="node",
        agent_id="test-agent",
        harness_id="test-harness",
        execution_id="execution-gate-test",
        trace_id="trace-gate-test",
        verifier_results=verifier_evidence,
    )
    return ExecutionEpisodeOutcome(
        session_id="session-gate-test",
        node_key="node",
        execution_id="execution-gate-test",
        trace_id="trace-gate-test",
        harness_id="test-harness",
        report=report,
        verifier_evidence=verifier_evidence,
        trace_event_refs=("trace-event:gate-test",),
        proposed_transitions=(
            ProposedStateTransition(
                node_key="node",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )


@dataclass(frozen=True)
class _StaticEvaluator:
    name: str
    contract: GateContract
    verdict: GateVerdict | None
    evidence_refs: tuple[str, ...] = ()

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        del session, node, outcome
        if self.verdict is None:
            return None
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            verdict=self.verdict,
            evidence_refs=self.evidence_refs,
            reason_code=f"test_{self.verdict.value}",
        )


def _registry(*evaluators: _StaticEvaluator) -> GateRegistry:
    return GateRegistry(
        evaluators,
        profile_ref="test.gate-profile",
        profile_version="1",
    )


def test_contract_applies_only_when_declared_filters_match() -> None:
    contract = GateContract(
        ref="test.contract",
        applies_to_nodes=("node",),
        triggers=("episode_complete",),
    )

    assert contract.applies("node", "episode_complete") is True
    assert contract.applies("other", "episode_complete") is False
    assert contract.applies("node", None) is False


@pytest.mark.asyncio
async def test_registry_retains_all_results_and_halt_wins() -> None:
    early = _StaticEvaluator(
        "early",
        GateContract(ref="test.early"),
        GateVerdict.PASS,
    )
    later = _StaticEvaluator(
        "later",
        GateContract(ref="test.later"),
        GateVerdict.REQUIRES_DECISION,
    )
    registry = _registry(early, later)
    session = _session(_policy_for(registry))

    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())

    assert result.verdict is GateVerdict.REQUIRES_DECISION
    assert result.disposition is GateDisposition.SAFETY_HALT
    assert [item.evaluator_ref for item in result.evaluator_results] == [
        "execution_integrity",
        "early",
        "later",
    ]
    assert result.safety_halt is not None
    assert result.safety_halt.original_proposal_digest == result.proposal_digest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy_factory", "expected_reason"),
    [
        (lambda registry: None, "gate_policy_missing"),
        (
            lambda registry: NodeGatePolicy(
                mode=GatePolicyMode.REQUIRED,
                profile_ref=registry.profile.ref,
                profile_version=registry.profile.version,
                profile_digest=gate_profile_digest(
                    profile_ref=registry.profile.ref,
                    profile_version=registry.profile.version,
                    contract_refs=(),
                ),
            ),
            "gate_profile_mismatch",
        ),
    ],
)
async def test_missing_or_mismatched_persisted_policy_is_not_authorizing(
    policy_factory: object,
    expected_reason: str,
) -> None:
    evaluator = _StaticEvaluator(
        "proof",
        GateContract(ref="test.proof"),
        GateVerdict.PASS,
    )
    registry = _registry(evaluator)
    policy = policy_factory(registry)  # type: ignore[operator]
    session = _session(policy)

    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())

    assert result.verdict is GateVerdict.NOT_PROVEN
    assert expected_reason in {item.reason_code for item in result.evaluator_results}
    assert result.authorized_proposal_digest is None


@pytest.mark.asyncio
async def test_evaluator_skip_is_not_proof() -> None:
    evaluator = _StaticEvaluator(
        "skip",
        GateContract(ref="test.skip"),
        None,
    )
    registry = _registry(evaluator)
    session = _session(_policy_for(registry))

    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())

    assert result.verdict is GateVerdict.NOT_PROVEN
    assert result.evaluator_results[-1].reason_code == "evaluator_returned_no_result"


@pytest.mark.asyncio
async def test_unknown_evidence_reference_and_advisory_block_fail_closed() -> None:
    forged = _StaticEvaluator(
        "forged",
        GateContract(ref="test.forged", severity=GateSeverity.ADVISORY),
        GateVerdict.BLOCK,
        evidence_refs=("not-in-admitted-outcome",),
    )
    registry = _registry(forged)
    session = _session(_policy_for(registry))

    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())

    assert result.verdict is GateVerdict.NOT_PROVEN
    assert result.evaluator_results[-1].reason_code == "unknown_evidence_reference"


@pytest.mark.asyncio
async def test_canonical_no_gate_policy_authorizes_only_the_original_proposal() -> None:
    registry = _registry()
    session = _session(BUILTIN_NO_GATE_POLICY)

    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())

    assert result.verdict is GateVerdict.NO_GATE_REQUIRED
    assert result.disposition is GateDisposition.AUTHORIZE_PROPOSAL
    assert result.authorized_proposal_digest == result.proposal.canonical_digest()
    assert result.gate_profile_digest == BUILTIN_NO_GATE_POLICY.profile_digest
    with pytest.raises(ValidationError, match="safety-halt GateResult"):
        Gate(result=result)


@pytest.mark.asyncio
async def test_gate_result_rejects_forged_aggregate_or_policy_binding() -> None:
    evaluator = _StaticEvaluator(
        "proof",
        GateContract(ref="test.proof"),
        GateVerdict.PASS,
    )
    registry = _registry(evaluator)
    session = _session(_policy_for(registry))
    valid = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())
    payload = valid.model_dump(mode="python")

    with pytest.raises(ValidationError, match="aggregate verdict"):
        GateResult.model_validate({**payload, "verdict": GateVerdict.BLOCK})

    forged_policy = payload["gate_policy"] | {
        "profile_digest": BUILTIN_NO_GATE_POLICY.profile_digest,
    }
    with pytest.raises(ValidationError, match="profile does not match gate policy"):
        GateResult.model_validate({**payload, "gate_policy": forged_policy})


@pytest.mark.asyncio
async def test_gate_result_identity_is_stable_and_not_serialized() -> None:
    evaluator = _StaticEvaluator(
        "proof",
        GateContract(ref="test.proof"),
        GateVerdict.PASS,
    )
    registry = _registry(evaluator)
    session = _session(_policy_for(registry))
    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())

    round_tripped = GateResult.model_validate_json(result.model_dump_json())

    assert "id" not in result.model_dump(mode="json")
    assert round_tripped.id == result.id


def test_feedback_record_rejects_mutable_free_form_detail() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        FeedbackRecord.model_validate(
            {
                "source": "test",
                "message": "typed feedback only",
                "detail": {"mutable": True},
            }
        )
