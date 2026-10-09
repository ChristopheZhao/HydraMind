"""Immutable cross-layer contracts for gate policy and evaluation results."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hydramind.control.episode_contracts import (
    FeedbackRecord,
    ProposedStateTransition,
    SessionTransitionProposal,
    VerifierResult,
)


def canonical_contract_digest(payload: Any) -> str:
    """Return the stable digest used by persisted contract references."""

    serialized = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


def gate_profile_digest(
    *,
    profile_ref: str,
    profile_version: str,
    contract_refs: tuple[tuple[str, str], ...],
) -> str:
    """Digest a gate-profile manifest; contract versions own semantic changes."""

    return canonical_contract_digest(
        {
            "profile_ref": profile_ref,
            "profile_version": profile_version,
            "contracts": [
                {"ref": ref, "version": version}
                for ref, version in contract_refs
            ],
        }
    )


class GatePolicyMode(StrEnum):
    REQUIRED = "required"
    NO_GATE_REQUIRED = "no_gate_required"


class NodeGatePolicy(BaseModel):
    """Pre-execution persisted reference to the gate profile for one node."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    mode: GatePolicyMode
    profile_ref: str = Field(min_length=1)
    profile_version: str = Field(min_length=1)
    profile_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


EXECUTION_INTEGRITY_CONTRACT = ("hydramind.gate.execution_integrity", "1")
VERIFIER_FEEDBACK_CONTRACT = ("hydramind.gate.verifier_feedback", "1")
NO_GATE_REQUIRED_CONTRACT = ("hydramind.gate.no_gate_required", "1")
SESSION_TRANSITION_CONTRACT = ("hydramind.gate.session_transition_integrity", "1")

BUILTIN_REQUIRED_PROFILE_REF = "hydramind.gate-profile.required-verifier"
BUILTIN_REQUIRED_PROFILE_VERSION = "1"
BUILTIN_REQUIRED_PROFILE_DIGEST = gate_profile_digest(
    profile_ref=BUILTIN_REQUIRED_PROFILE_REF,
    profile_version=BUILTIN_REQUIRED_PROFILE_VERSION,
    contract_refs=(EXECUTION_INTEGRITY_CONTRACT, VERIFIER_FEEDBACK_CONTRACT),
)
BUILTIN_REQUIRED_GATE_POLICY = NodeGatePolicy(
    mode=GatePolicyMode.REQUIRED,
    profile_ref=BUILTIN_REQUIRED_PROFILE_REF,
    profile_version=BUILTIN_REQUIRED_PROFILE_VERSION,
    profile_digest=BUILTIN_REQUIRED_PROFILE_DIGEST,
)

BUILTIN_NO_GATE_PROFILE_REF = "hydramind.gate-profile.no-gate-required"
BUILTIN_NO_GATE_PROFILE_VERSION = "1"
BUILTIN_NO_GATE_PROFILE_DIGEST = gate_profile_digest(
    profile_ref=BUILTIN_NO_GATE_PROFILE_REF,
    profile_version=BUILTIN_NO_GATE_PROFILE_VERSION,
    contract_refs=(EXECUTION_INTEGRITY_CONTRACT, NO_GATE_REQUIRED_CONTRACT),
)
BUILTIN_NO_GATE_POLICY = NodeGatePolicy(
    mode=GatePolicyMode.NO_GATE_REQUIRED,
    profile_ref=BUILTIN_NO_GATE_PROFILE_REF,
    profile_version=BUILTIN_NO_GATE_PROFILE_VERSION,
    profile_digest=BUILTIN_NO_GATE_PROFILE_DIGEST,
)

BUILTIN_SESSION_TRANSITION_PROFILE_REF = (
    "hydramind.gate-profile.session-transition-integrity"
)
BUILTIN_SESSION_TRANSITION_PROFILE_VERSION = "1"
BUILTIN_SESSION_TRANSITION_PROFILE_DIGEST = gate_profile_digest(
    profile_ref=BUILTIN_SESSION_TRANSITION_PROFILE_REF,
    profile_version=BUILTIN_SESSION_TRANSITION_PROFILE_VERSION,
    contract_refs=(SESSION_TRANSITION_CONTRACT,),
)
BUILTIN_SESSION_TRANSITION_POLICY = NodeGatePolicy(
    mode=GatePolicyMode.REQUIRED,
    profile_ref=BUILTIN_SESSION_TRANSITION_PROFILE_REF,
    profile_version=BUILTIN_SESSION_TRANSITION_PROFILE_VERSION,
    profile_digest=BUILTIN_SESSION_TRANSITION_PROFILE_DIGEST,
)


class CheckCategory(StrEnum):
    """What a check guards (ADR-0015 D1); Control routes on it, the gate does not."""

    LEGALITY = "legality"
    DELIVERY = "delivery"


class CheckStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNVERIFIABLE = "unverifiable"


class GateDisposition(StrEnum):
    AUTHORIZE_PROPOSAL = "authorize_proposal"
    SAFETY_HALT = "safety_halt"


class SafetyHalt(BaseModel):
    """Typed halt bound to, but never authorizing, the original proposal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    node_key: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    outcome_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    original_proposal_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class GateEvaluatorResult(BaseModel):
    """One check fact; ``evaluator_ref`` is its identity within a GateResult."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    evaluator_ref: str = Field(min_length=1)
    contract_ref: str = Field(min_length=1)
    contract_version: str = Field(min_length=1)
    contract_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    category: CheckCategory
    status: CheckStatus
    consumed_verifier_result_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    feedback: tuple[FeedbackRecord, ...] = ()
    reason_code: str = Field(min_length=1)


class EpisodeGateSubject(BaseModel):
    """Identity of one admitted node-episode proposal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["episode"] = "episode"
    session_id: str = Field(min_length=1)
    node_key: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    outcome_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    proposal: ProposedStateTransition

    @model_validator(mode="after")
    def _validate_node(self) -> EpisodeGateSubject:
        if self.proposal.node_key != self.node_key:
            raise ValueError("proposal node does not match gate subject node")
        return self


class SessionGateSubject(BaseModel):
    """Identity of one typed Orchestrator session-transition proposal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["session"] = "session"
    session_id: str = Field(min_length=1)
    proposal: SessionTransitionProposal

    @model_validator(mode="after")
    def _validate_session(self) -> SessionGateSubject:
        if self.proposal.session_id != self.session_id:
            raise ValueError("proposal session does not match gate subject session")
        return self


GateSubject = Annotated[
    EpisodeGateSubject | SessionGateSubject,
    Field(discriminator="kind"),
]


class GateResult(BaseModel):
    """The sole immutable gate authority for one typed transition proposal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: GateSubject
    proposal_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    gate_policy: NodeGatePolicy | None
    gate_profile_ref: str = Field(min_length=1)
    gate_profile_version: str = Field(min_length=1)
    gate_profile_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    evaluator_results: tuple[GateEvaluatorResult, ...]
    consumed_verifier_evidence: tuple[VerifierResult, ...] = ()
    disposition: GateDisposition
    authorized_proposal_digest: str | None = None
    safety_halt: SafetyHalt | None = None

    @property
    def id(self) -> str:
        payload = self.model_dump(
            mode="json",
            include=set(type(self).model_fields),
        )
        return f"gate-result:{canonical_contract_digest(payload)}"

    @property
    def session_id(self) -> str:
        return self.subject.session_id

    @property
    def proposal(self) -> ProposedStateTransition | SessionTransitionProposal:
        return self.subject.proposal

    @model_validator(mode="after")
    def _validate_binding(self) -> GateResult:
        if not self.evaluator_results:
            raise ValueError("GateResult requires evaluator results")
        fact_ids = [item.evaluator_ref for item in self.evaluator_results]
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("GateResult check facts must have unique identities")
        declared_consumed_ids = {
            result_id
            for result in self.evaluator_results
            for result_id in result.consumed_verifier_result_ids
        }
        actual_consumed_ids = {
            evidence.result_id for evidence in self.consumed_verifier_evidence
        }
        if len(actual_consumed_ids) != len(self.consumed_verifier_evidence):
            raise ValueError("consumed verifier evidence contains duplicate identities")
        if declared_consumed_ids != actual_consumed_ids:
            raise ValueError("consumed verifier evidence does not match evaluator claims")
        expected_proposal_digest = self.proposal.canonical_digest()
        if self.proposal_digest != expected_proposal_digest:
            raise ValueError("proposal_digest does not match proposal")
        authorizing = all(
            item.status is CheckStatus.PASSED for item in self.evaluator_results
        )
        if authorizing:
            if self.gate_policy is None:
                raise ValueError("authorization requires a persisted gate policy")
            if (
                self.gate_policy.profile_ref != self.gate_profile_ref
                or self.gate_policy.profile_version != self.gate_profile_version
                or self.gate_policy.profile_digest != self.gate_profile_digest
            ):
                raise ValueError("authorizing profile does not match gate policy")
            no_gate_fact = any(
                item.contract_ref == NO_GATE_REQUIRED_CONTRACT[0]
                for item in self.evaluator_results
            )
            no_gate_policy = self.gate_policy.mode is GatePolicyMode.NO_GATE_REQUIRED
            if no_gate_fact != no_gate_policy or (
                no_gate_policy and self.gate_policy != BUILTIN_NO_GATE_POLICY
            ):
                raise ValueError(
                    "no-gate authorization requires the canonical built-in policy"
                )
            if self.disposition is not GateDisposition.AUTHORIZE_PROPOSAL:
                raise ValueError("all-passed facts must authorize the proposal")
            if self.authorized_proposal_digest != self.proposal_digest:
                raise ValueError("authorization must bind the original proposal")
            if self.safety_halt is not None:
                raise ValueError("authorization cannot carry a safety halt")
        else:
            if self.disposition is not GateDisposition.SAFETY_HALT:
                raise ValueError("a non-passed fact must halt the proposal")
            if self.authorized_proposal_digest is not None:
                raise ValueError("safety halt cannot authorize the proposal")
            if self.safety_halt is None:
                raise ValueError("a non-passed fact requires a typed safety halt")
            if not isinstance(self.subject, EpisodeGateSubject):
                raise ValueError("session transition GateResult cannot be a safety halt")
            if (
                self.safety_halt.session_id != self.session_id
                or self.safety_halt.node_key != self.subject.node_key
                or self.safety_halt.execution_id != self.subject.execution_id
                or self.safety_halt.outcome_digest != self.subject.outcome_digest
                or self.safety_halt.original_proposal_digest != self.proposal_digest
            ):
                raise ValueError("safety halt identity does not match gate result")
        return self


__all__ = [
    "BUILTIN_NO_GATE_POLICY",
    "BUILTIN_REQUIRED_GATE_POLICY",
    "BUILTIN_SESSION_TRANSITION_POLICY",
    "EXECUTION_INTEGRITY_CONTRACT",
    "NO_GATE_REQUIRED_CONTRACT",
    "SESSION_TRANSITION_CONTRACT",
    "VERIFIER_FEEDBACK_CONTRACT",
    "CheckCategory",
    "CheckStatus",
    "EpisodeGateSubject",
    "GateDisposition",
    "GateEvaluatorResult",
    "GatePolicyMode",
    "GateResult",
    "GateSubject",
    "NodeGatePolicy",
    "SafetyHalt",
    "SessionGateSubject",
    "canonical_contract_digest",
    "gate_profile_digest",
]
