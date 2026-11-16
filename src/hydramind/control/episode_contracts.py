"""Immutable cross-layer wire contracts for one execution episode.

This module contains representation only: Harnesses produce these values and
Control admits them.  It owns no orchestration strategy, gate policy, or durable
transition decision, and must never import ``hydramind.orchestration``.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hydramind.harness.base import InvocationResult


class VerifierProofStatus(StrEnum):
    """Canonical proof semantics emitted by a verifier."""

    PROVEN = "proven"
    FAILED = "failed"
    NOT_PROVEN = "not_proven"
    DEGRADED = "degraded"


class ArtifactVerificationEvidence(BaseModel):
    """Typed artifact facts used to derive a deterministic proof status."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_artifact_available: bool = True
    present_refs: tuple[str, ...] = ()
    missing_refs: tuple[str, ...] = ()
    invalid_refs: tuple[str, ...] = ()


class VerifierResult(BaseModel):
    """Provenance-complete verifier evidence attached to an episode report."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str | None = None
    node_key: str | None = None
    execution_id: str | None = None
    trace_id: str | None = None
    evaluator_ref: str = Field(min_length=1)
    evaluator_profile_ref: str = Field(min_length=1)
    evaluator_profile_version: str = Field(min_length=1)
    evaluator_profile_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    task_contract_ref: str = Field(min_length=1)
    task_contract_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    quality_contract_ref: str | None = None
    quality_contract_digest: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    proof_status: VerifierProofStatus
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    artifact_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    artifact_evidence: ArtifactVerificationEvidence | None = None

    @property
    def result_id(self) -> str:
        payload = self.model_dump(
            mode="json",
            include=set(type(self).model_fields),
        )
        serialized = json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return f"verifier:sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


class FeedbackRecord(BaseModel):
    """Task-level feedback that can drive revise/replan decisions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    message: str
    target_node_key: str | None = None
    severity: str = "info"
    evidence_refs: tuple[str, ...] = ()


class AgentReport(BaseModel):
    """The report portion of a complete execution-episode outcome."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_key: str
    agent_id: str
    harness_id: str | None = Field(
        default=None,
        description="ExecutionHarness identity that produced this report.",
    )
    execution_id: str | None = None
    trace_id: str | None = None
    lease_token: str | None = None
    output: dict[str, Any] = Field(default_factory=dict)
    boundary_event: str | None = Field(
        default=None,
        description="Named lifecycle marker the agent emits (used by gates in S3).",
    )
    gate_triggers: tuple[str, ...] = Field(
        default=(),
        description="Gate names the agent thinks should fire. Advisory only.",
    )
    verifier_results: tuple[VerifierResult, ...] = ()
    feedback: tuple[FeedbackRecord, ...] = ()
    error: str | None = None

    def persisted_output(self) -> dict[str, Any]:
        """Return output plus typed feedback evidence for node execution storage."""

        persisted = dict(self.output)
        if self.verifier_results:
            persisted["_verifier_results"] = [
                item.model_dump(mode="json") for item in self.verifier_results
            ]
        if self.feedback:
            persisted["_feedback"] = [
                item.model_dump(mode="json") for item in self.feedback
            ]
        return persisted


class FailureCategory(StrEnum):
    """Typed failure classification for an execution episode."""

    NONE = "none"
    MODEL_ERROR = "model_error"
    TOOL_ERROR = "tool_error"
    UNRESOLVED_TOOL_CALLS = "unresolved_tool_calls"
    VERIFICATION_FAILED = "verification_failed"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class ModelInvocationEvidence(BaseModel):
    """Typed evidence for one model invocation made during the episode."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_id: str | None = None
    round_no: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    stop_reason: str | None = None
    trace_id: str | None = None


class ToolPermissionViolation(BaseModel):
    """One model-requested call outside its episode's permitted tool set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trace_id: str = Field(min_length=1)
    model_round_no: int = Field(ge=0)
    call_index: int = Field(ge=0)
    tool_call_id: str
    tool_name: str
    allowed_tool_names: tuple[str, ...]


class ToolCallEvidence(BaseModel):
    """Typed evidence for one tool-call occurrence inside the episode."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    tool_name: str
    round_no: int = Field(default=0, ge=0)
    is_error: bool = False
    effect_request_id: str | None = None



class AgentExecutionTrace(BaseModel):
    """Observation coordinates for the actual Agent execution."""

    model_config = ConfigDict(frozen=True)
    trace_id: str
    session_id: str = ""
    node_key: str | None = None
    execution_id: str | None = None
    assignment_id: str | None = None


class ExecutionEpisodeResult(BaseModel):
    """Raw Agent output and actual invocation/tool evidence; no transition."""

    model_config = ConfigDict(frozen=True)
    invocation: InvocationResult
    harness_id: str
    model_invocations: tuple[ModelInvocationEvidence, ...] = ()
    tool_evidence: tuple[ToolCallEvidence, ...] = ()
    tool_permission_violations: tuple[ToolPermissionViolation, ...] = ()
    trace_event_refs: tuple[str, ...] = ()


class ExecutionReceipt(BaseModel):
    """Immutable Harness result, without completion authority or lifecycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    request_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    trace: AgentExecutionTrace
    capture_lease_token: str = Field(min_length=1)
    result: ExecutionEpisodeResult

    @field_validator("result")
    @classmethod
    def _without_debug_payload(cls, value: ExecutionEpisodeResult) -> ExecutionEpisodeResult:
        sanitized = value.model_copy(update={
            "invocation": value.invocation.model_copy(update={"raw": {}}),
        })
        return sanitized.model_copy(deep=True)

    def canonical_digest(self) -> str:
        serialized = json.dumps(self.model_dump(mode="json"), allow_nan=False,
                                ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"

class ProposedTransitionKind(StrEnum):
    """Typed control transition the Harness proposes, but never authorizes."""

    COMPLETE = "complete"
    FAIL = "fail"
    REQUEUE = "requeue"


class ProposedStateTransition(BaseModel):
    """One advisory transition proposal for the current episode node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_key: str
    kind: ProposedTransitionKind
    reason: str = ""

    def canonical_digest(self) -> str:
        serialized = json.dumps(
            self.model_dump(mode="json"),
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


class SessionTransitionKind(StrEnum):
    """Orchestrator-owned terminal proposal kinds supported by S3."""

    COMPLETE = "complete"


class CommittedNodeTransitionRef(BaseModel):
    """Immutable reference proving one node transition already committed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_key: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    outcome_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    gate_result_id: str = Field(min_length=1)
    transition_authorization_digest: str = Field(
        pattern=r"^sha256:[0-9a-f]{64}$"
    )


class SessionTransitionProposal(BaseModel):
    """Typed Orchestrator proposal emitted only when the DAG is exhausted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    kind: SessionTransitionKind
    workflow_version: str = Field(min_length=1)
    workflow_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    committed_nodes: tuple[CommittedNodeTransitionRef, ...]
    # Named by the decider (ADR-0014 D1); Control derives the summary from them.
    result_nodes: tuple[str, ...]

    def canonical_digest(self) -> str:
        serialized = json.dumps(
            self.model_dump(mode="json"),
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


class RecoverySignalKind(StrEnum):
    RETRYABLE = "retryable"
    NON_RETRYABLE = "non_retryable"
    NEEDS_REPLAN = "needs_replan"


class RecoverySignal(BaseModel):
    """Typed recovery signal emitted by a Harness without choosing Control policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: RecoverySignalKind
    failure: FailureCategory = FailureCategory.NONE
    detail: str = ""


class ExecutionEpisodeOutcome(BaseModel):
    """Complete immutable node-occurrence proposal admitted by Control."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(min_length=1)
    node_key: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    harness_id: str = Field(min_length=1)
    lease_token: str | None = None
    source_receipt_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    report: AgentReport
    failure: FailureCategory = FailureCategory.NONE
    final_result: str | None = None
    model_invocations: tuple[ModelInvocationEvidence, ...] = ()
    tool_evidence: tuple[ToolCallEvidence, ...] = ()
    tool_permission_violations: tuple[ToolPermissionViolation, ...] = ()
    verifier_evidence: tuple[VerifierResult, ...] = ()
    trace_event_refs: tuple[str, ...] = ()
    proposed_transitions: tuple[ProposedStateTransition, ...] = ()
    recovery_signals: tuple[RecoverySignal, ...] = ()

    def canonical_json(self) -> str:
        """Return the strict, stable JSON representation of this occurrence."""

        return json.dumps(
            self.model_dump(mode="json"),
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    def canonical_digest(self) -> str:
        """Return the stable SHA-256 digest of the occurrence envelope."""

        serialized = self.canonical_json()
        return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


def episode_result_content(outcome: ExecutionEpisodeOutcome) -> str:
    """Project full canonical content from the final authoritative outcome."""

    if outcome.final_result is not None:
        return outcome.final_result
    text = outcome.report.output.get("text")
    if isinstance(text, str):
        return text
    return json.dumps(outcome.report.output, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


__all__ = [
    "AgentExecutionTrace",
    "AgentReport",
    "ArtifactVerificationEvidence",
    "CommittedNodeTransitionRef",
    "ExecutionEpisodeOutcome",
    "ExecutionEpisodeResult",
    "ExecutionReceipt",
    "FailureCategory",
    "FeedbackRecord",
    "ModelInvocationEvidence",
    "ProposedStateTransition",
    "ProposedTransitionKind",
    "RecoverySignal",
    "RecoverySignalKind",
    "SessionTransitionKind",
    "SessionTransitionProposal",
    "ToolCallEvidence",
    "ToolPermissionViolation",
    "VerifierProofStatus",
    "VerifierResult",
    "episode_result_content",
]
