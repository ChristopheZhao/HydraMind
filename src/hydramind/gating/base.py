"""Gate contracts, evaluators, and fail-closed result aggregation."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from hydramind.control.control_plane import GateFn
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    FailureCategory,
)
from hydramind.control.gate_contracts import (
    BUILTIN_NO_GATE_POLICY,
    EXECUTION_INTEGRITY_CONTRACT,
    NO_GATE_REQUIRED_CONTRACT,
    VERIFIER_FEEDBACK_CONTRACT,
    EpisodeGateSubject,
    GateDisposition,
    GateEvaluatorResult,
    GatePolicyMode,
    GateResult,
    GateVerdict,
    NodeGatePolicy,
    SafetyHalt,
    SafetyHaltKind,
    canonical_contract_digest,
    gate_profile_digest,
)
from hydramind.control.models import NodeState, RuntimeSession
from hydramind.control.verifier_contracts import (
    persisted_contract_provenance,
    task_contract_has_verification_obligation,
)


class GateSeverity(StrEnum):
    ADVISORY = "advisory"
    BLOCKING = "blocking"


class GateContract(BaseModel):
    """Typed declaration of what a gate guards. Data, not code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(min_length=1)
    version: str = Field(default="1", min_length=1)
    description: str = ""
    triggers: tuple[str, ...] = Field(
        default=(),
        description="boundary_event names that activate this gate; empty = always-on.",
    )
    applies_to_nodes: tuple[str, ...] = Field(
        default=(),
        description="node keys this gate applies to; empty = all nodes.",
    )
    severity: GateSeverity = GateSeverity.ADVISORY
    timeout_seconds: float | None = None

    @property
    def digest(self) -> str:
        payload = self.model_dump(
            mode="json",
            include=set(type(self).model_fields),
        )
        return canonical_contract_digest(payload)

    def applies(self, node_key: str, boundary_event: str | None) -> bool:
        node_ok = (not self.applies_to_nodes) or node_key in self.applies_to_nodes
        trigger_ok = (
            (not self.triggers)
            or (boundary_event is not None and boundary_event in self.triggers)
        )
        return node_ok and trigger_ok


class GateProfile(BaseModel):
    """Canonical identity of one ordered registry profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(min_length=1)
    version: str = Field(min_length=1)
    contract_refs: tuple[tuple[str, str], ...]

    @property
    def digest(self) -> str:
        return gate_profile_digest(
            profile_ref=self.ref,
            profile_version=self.version,
            contract_refs=self.contract_refs,
        )


@runtime_checkable
class GateEvaluator(Protocol):
    """Runnable evaluator that emits one typed result when applicable."""

    name: str
    contract: GateContract

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None: ...


_INTEGRITY_CONTRACT = GateContract(
    ref=EXECUTION_INTEGRITY_CONTRACT[0],
    version=EXECUTION_INTEGRITY_CONTRACT[1],
    description="Execution failures cannot authorize the reported proposal.",
    severity=GateSeverity.BLOCKING,
)
_NO_GATE_CONTRACT = GateContract(
    ref=NO_GATE_REQUIRED_CONTRACT[0],
    version=NO_GATE_REQUIRED_CONTRACT[1],
    description="Explicit persisted policy declares no domain gate is required.",
)


class _ExecutionIntegrityEvaluator:
    name = "execution_integrity"
    contract = _INTEGRITY_CONTRACT

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session, node
        failed = outcome.failure in {
            FailureCategory.MODEL_ERROR,
            FailureCategory.TOOL_ERROR,
            FailureCategory.UNRESOLVED_TOOL_CALLS,
            FailureCategory.TIMEOUT,
            FailureCategory.UNKNOWN,
        } or outcome.report.error is not None
        return _evaluator_result(
            evaluator_ref=self.name,
            contract=self.contract,
            verdict=GateVerdict.BLOCK if failed else GateVerdict.PASS,
            reason_code="execution_failed" if failed else "execution_integrity_proven",
            evidence_refs=outcome.trace_event_refs,
        )


class GateRegistry:
    """Evaluate one persisted gate policy and retain every applicable result."""

    def __init__(
        self,
        evaluators: Iterable[GateEvaluator] | None = None,
        *,
        profile_ref: str,
        profile_version: str = "1",
    ) -> None:
        self._evaluators: tuple[GateEvaluator, ...] = tuple(evaluators or ())
        self._profile_ref = profile_ref
        self._profile_version = profile_version

    @property
    def profile(self) -> GateProfile:
        return GateProfile(
            ref=self._profile_ref,
            version=self._profile_version,
            contract_refs=(
                EXECUTION_INTEGRITY_CONTRACT,
                *tuple(
                    (evaluator.contract.ref, evaluator.contract.version)
                    for evaluator in self._evaluators
                ),
            ),
        )

    def applicable(
        self, node_key: str, boundary_event: str | None
    ) -> list[GateEvaluator]:
        return [
            evaluator
            for evaluator in self._evaluators
            if evaluator.contract.applies(node_key, boundary_event)
        ]

    def to_gate_fn(self) -> GateFn:
        async def _gate_fn(
            session: RuntimeSession,
            node: NodeState,
            outcome: ExecutionEpisodeOutcome,
        ) -> GateResult:
            policy = _node_policy(session, node.key)
            results = [
                await _ExecutionIntegrityEvaluator().evaluate(session, node, outcome)
            ]
            if policy is None:
                results.append(
                    _not_proven_result(
                        contract=_INTEGRITY_CONTRACT,
                        evaluator_ref="gate_policy",
                        reason_code="gate_policy_missing",
                    )
                )
            elif policy.mode is GatePolicyMode.NO_GATE_REQUIRED:
                if policy != BUILTIN_NO_GATE_POLICY:
                    results.append(
                        _not_proven_result(
                            contract=_NO_GATE_CONTRACT,
                            evaluator_ref="no_gate_required_policy",
                            reason_code="no_gate_policy_mismatch",
                        )
                    )
                else:
                    results.append(
                        _evaluator_result(
                            evaluator_ref="no_gate_required_policy",
                            contract=_NO_GATE_CONTRACT,
                            verdict=GateVerdict.NO_GATE_REQUIRED,
                            reason_code="persisted_no_gate_policy",
                        )
                    )
                    no_gate_profile = GateProfile(
                        ref=policy.profile_ref,
                        version=policy.profile_version,
                        contract_refs=(
                            EXECUTION_INTEGRITY_CONTRACT,
                            NO_GATE_REQUIRED_CONTRACT,
                        ),
                    )
                    return _aggregate_gate_result(
                        session=session,
                        node=node,
                        outcome=outcome,
                        policy=policy,
                        profile=no_gate_profile,
                        results=results,
                    )
            elif not _policy_matches_profile(policy, self.profile):
                results.append(
                    _not_proven_result(
                        contract=_INTEGRITY_CONTRACT,
                        evaluator_ref="gate_profile",
                        reason_code="gate_profile_mismatch",
                    )
                )
            else:
                applicable = self.applicable(
                    node.key,
                    outcome.report.boundary_event,
                )
                provenance = persisted_contract_provenance(
                    session=session,
                    node_key=node.key,
                )
                contract_provenance_invalid = bool(
                    provenance is not None
                    and (
                        provenance.issue is not None
                        or provenance.task_contract is None
                    )
                )
                if contract_provenance_invalid:
                    results.append(
                        _not_proven_result(
                            contract=_INTEGRITY_CONTRACT,
                            evaluator_ref="task_contract_provenance",
                            reason_code="task_contract_provenance_not_proven",
                        )
                    )
                verifier_gate_required = bool(
                    provenance is not None
                    and provenance.task_contract is not None
                    and task_contract_has_verification_obligation(
                        provenance.task_contract
                    )
                )
                applicable_contract_refs = {
                    (item.contract.ref, item.contract.version)
                    for item in applicable
                }
                if (
                    verifier_gate_required
                    and VERIFIER_FEEDBACK_CONTRACT not in applicable_contract_refs
                ):
                    results.append(
                        _not_proven_result(
                            contract=_INTEGRITY_CONTRACT,
                            evaluator_ref="gate_registry",
                            reason_code="required_verifier_gate_missing",
                        )
                    )
                elif not applicable:
                    results.append(
                        _not_proven_result(
                            contract=_INTEGRITY_CONTRACT,
                            evaluator_ref="gate_registry",
                            reason_code="no_applicable_evaluator",
                        )
                    )
                for evaluator in applicable:
                    try:
                        result = await evaluator.evaluate(session, node, outcome)
                    except Exception:
                        result = _not_proven_result(
                            contract=evaluator.contract,
                            evaluator_ref=evaluator.name,
                            reason_code="evaluator_error",
                        )
                    if result is None:
                        result = _not_proven_result(
                            contract=evaluator.contract,
                            evaluator_ref=evaluator.name,
                            reason_code="evaluator_returned_no_result",
                        )
                    results.append(
                        _validated_evaluator_result(
                            evaluator=evaluator,
                            result=result,
                            outcome=outcome,
                        )
                    )

            return _aggregate_gate_result(
                session=session,
                node=node,
                outcome=outcome,
                policy=policy,
                profile=self.profile,
                results=results,
            )

        return _gate_fn


def _node_policy(session: RuntimeSession, node_key: str) -> NodeGatePolicy | None:
    return session.workflow_blueprint.node_spec(node_key).gate_policy


def _policy_matches_profile(policy: NodeGatePolicy, profile: GateProfile) -> bool:
    return (
        policy.mode is GatePolicyMode.REQUIRED
        and policy.profile_ref == profile.ref
        and policy.profile_version == profile.version
        and policy.profile_digest == profile.digest
    )


def _evaluator_result(
    *,
    evaluator_ref: str,
    contract: GateContract,
    verdict: GateVerdict,
    reason_code: str,
    consumed_verifier_result_ids: tuple[str, ...] = (),
    evidence_refs: tuple[str, ...] = (),
) -> GateEvaluatorResult:
    return GateEvaluatorResult(
        evaluator_ref=evaluator_ref,
        contract_ref=contract.ref,
        contract_version=contract.version,
        contract_digest=contract.digest,
        verdict=verdict,
        consumed_verifier_result_ids=consumed_verifier_result_ids,
        evidence_refs=evidence_refs,
        reason_code=reason_code,
    )


def _not_proven_result(
    *,
    contract: GateContract,
    evaluator_ref: str,
    reason_code: str,
) -> GateEvaluatorResult:
    return _evaluator_result(
        evaluator_ref=evaluator_ref,
        contract=contract,
        verdict=GateVerdict.NOT_PROVEN,
        reason_code=reason_code,
    )


def _validated_evaluator_result(
    *,
    evaluator: GateEvaluator,
    result: GateEvaluatorResult,
    outcome: ExecutionEpisodeOutcome,
) -> GateEvaluatorResult:
    contract_matches = (
        result.evaluator_ref == evaluator.name
        and result.contract_ref == evaluator.contract.ref
        and result.contract_version == evaluator.contract.version
        and result.contract_digest == evaluator.contract.digest
    )
    evidence_ids = {item.result_id for item in outcome.verifier_evidence}
    evidence_matches = set(result.consumed_verifier_result_ids).issubset(evidence_ids)
    allowed_refs = {
        outcome.trace_id,
        *outcome.trace_event_refs,
        *(
            ref
            for item in outcome.verifier_evidence
            for ref in (*item.artifact_refs, *item.evidence_refs)
        ),
        *(item.tool_call_id for item in outcome.tool_evidence),
        *(
            item.effect_request_id
            for item in outcome.tool_evidence
            if item.effect_request_id is not None
        ),
    }
    reference_matches = set(result.evidence_refs).issubset(allowed_refs)
    block_allowed = not (
        result.verdict is GateVerdict.BLOCK
        and evaluator.contract.severity is not GateSeverity.BLOCKING
    )
    if contract_matches and evidence_matches and reference_matches and block_allowed:
        return result
    reason_code = (
        "evaluator_contract_mismatch"
        if not contract_matches
        else "unknown_consumed_evidence"
        if not evidence_matches
        else "unknown_evidence_reference"
        if not reference_matches
        else "advisory_evaluator_returned_block"
    )
    return _not_proven_result(
        contract=evaluator.contract,
        evaluator_ref=evaluator.name,
        reason_code=reason_code,
    )


def _aggregate_gate_result(
    *,
    session: RuntimeSession,
    node: NodeState,
    outcome: ExecutionEpisodeOutcome,
    policy: NodeGatePolicy | None,
    profile: GateProfile,
    results: list[GateEvaluatorResult],
) -> GateResult:
    verdicts = {result.verdict for result in results}
    if GateVerdict.BLOCK in verdicts:
        verdict = GateVerdict.BLOCK
    elif GateVerdict.REQUIRES_DECISION in verdicts:
        verdict = GateVerdict.REQUIRES_DECISION
    elif GateVerdict.NOT_PROVEN in verdicts:
        verdict = GateVerdict.NOT_PROVEN
    elif GateVerdict.NO_GATE_REQUIRED in verdicts:
        verdict = GateVerdict.NO_GATE_REQUIRED
    else:
        verdict = GateVerdict.PASS

    proposal = outcome.proposed_transitions[0]
    proposal_digest = proposal.canonical_digest()
    consumed_ids = {
        result_id
        for result in results
        for result_id in result.consumed_verifier_result_ids
    }
    consumed_by_id = {
        evidence.result_id: evidence
        for evidence in outcome.verifier_evidence
        if evidence.result_id in consumed_ids
    }
    consumed_evidence = tuple(
        consumed_by_id[result_id]
        for result_id in sorted(consumed_by_id)
    )
    authorizing = verdict in {
        GateVerdict.PASS,
        GateVerdict.NO_GATE_REQUIRED,
    }
    halt_kind = {
        GateVerdict.BLOCK: SafetyHaltKind.BLOCK,
        GateVerdict.REQUIRES_DECISION: SafetyHaltKind.AWAIT_DECISION,
        GateVerdict.NOT_PROVEN: SafetyHaltKind.NOT_PROVEN,
    }.get(verdict)
    safety_halt = (
        None
        if halt_kind is None
        else SafetyHalt(
            kind=halt_kind,
            session_id=session.id,
            node_key=node.key,
            execution_id=outcome.execution_id,
            outcome_digest=outcome.canonical_digest(),
            original_proposal_digest=proposal_digest,
        )
    )
    return GateResult(
        subject=EpisodeGateSubject(
            session_id=session.id,
            node_key=node.key,
            execution_id=outcome.execution_id,
            trace_id=outcome.trace_id,
            outcome_digest=outcome.canonical_digest(),
            proposal=proposal,
        ),
        proposal_digest=proposal_digest,
        gate_policy=policy,
        gate_profile_ref=profile.ref,
        gate_profile_version=profile.version,
        gate_profile_digest=profile.digest,
        evaluator_results=tuple(results),
        consumed_verifier_evidence=consumed_evidence,
        verdict=verdict,
        disposition=(
            GateDisposition.AUTHORIZE_PROPOSAL
            if authorizing
            else GateDisposition.SAFETY_HALT
        ),
        authorized_proposal_digest=proposal_digest if authorizing else None,
        safety_halt=safety_halt,
    )


__all__ = [
    "GateContract",
    "GateEvaluator",
    "GateProfile",
    "GateRegistry",
    "GateSeverity",
]
