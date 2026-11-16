"""Fail-closed validation for execution-episode outcome admission."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

import hydramind.control.interaction_turn_lease as turn_lease_bookkeeping
import hydramind.control.session_execution as execution_bookkeeping
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    FailureCategory,
    ProposedTransitionKind,
    ToolCallEvidence,
    VerifierProofStatus,
)
from hydramind.control.interaction_state import TurnStatus, durable_interaction_id
from hydramind.control.models import NodeAttempt, RuntimeSession
from hydramind.control.states import (
    AttemptStatus,
    EffectRequestStatus,
    ExecutionLeaseMode,
    NodeStatus,
    SessionStatus,
    ToolExecutionStatus,
)


class EpisodeAdmissionError(RuntimeError):
    """Raised when an outcome cannot authorize use of its reported evidence."""


class EpisodeAdmissionConflictError(EpisodeAdmissionError):
    """Raised when one execution id is reused for a different outcome digest."""


class EpisodeAdmissionStatus(StrEnum):
    ADMITTED = "admitted"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class EpisodeAdmissionResult:
    """Typed result carrying only a deep-isolated canonical snapshot."""

    status: EpisodeAdmissionStatus
    snapshot: ExecutionEpisodeOutcome
    attempt_id: str
    digest: str


@dataclass(frozen=True)
class ChildEpisodeAdmissionResult:
    """Validated child occurrence bound to one durable interaction turn."""

    status: EpisodeAdmissionStatus
    snapshot: ExecutionEpisodeOutcome
    interaction_id: str
    turn_index: int
    attempt_id: str
    parent_attempt_id: str
    digest: str


def validate_episode_outcome(
    session: RuntimeSession,
    outcome: ExecutionEpisodeOutcome,
    *,
    as_of: datetime,
) -> EpisodeAdmissionResult:
    """Validate one immutable occurrence without mutating ``session``."""

    snapshot = ExecutionEpisodeOutcome.model_validate_json(outcome.canonical_json())
    if snapshot.session_id != session.id:
        raise EpisodeAdmissionError(
            f"outcome session_id {snapshot.session_id!r} does not match {session.id!r}"
        )
    try:
        attempt, node = execution_bookkeeping.find_attempt_by_id(
            session, snapshot.execution_id
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise EpisodeAdmissionError(str(exc)) from exc

    if attempt.assignment_id is None:
        raise EpisodeAdmissionError("node execution assignment binding is missing")
    execution_bookkeeping.validate_execution_snapshot(session, attempt, require_current=False)
    assert attempt.node_spec_snapshot is not None
    if attempt.node_spec_snapshot.config.get("execution_mode") == "subagent":
        receipt = execution_bookkeeping.validated_execution_receipt(session, attempt, require_current=False)
        execution_bookkeeping.validate_outcome_receipt(attempt, snapshot, receipt)
    elif snapshot.source_receipt_digest is not None:
        raise EpisodeAdmissionError("non-SUBAGENT execution cannot reference a receipt")
    digest = snapshot.canonical_digest()
    if attempt.admitted_outcome_digest is not None:
        if attempt.admitted_outcome_digest != digest:
            raise EpisodeAdmissionConflictError(
                f"execution {snapshot.execution_id!r} already admitted a different outcome"
            )
        if attempt.admitted_outcome is None:
            raise EpisodeAdmissionConflictError(
                f"execution {snapshot.execution_id!r} has a digest without its outcome"
            )
        if attempt.admitted_outcome.canonical_digest() != digest:
            raise EpisodeAdmissionConflictError(
                f"execution {snapshot.execution_id!r} stored outcome digest is inconsistent"
            )
        durable_snapshot = ExecutionEpisodeOutcome.model_validate_json(
            attempt.admitted_outcome.canonical_json()
        )
        return EpisodeAdmissionResult(
            status=EpisodeAdmissionStatus.DUPLICATE,
            snapshot=durable_snapshot,
            attempt_id=attempt.id,
            digest=digest,
        )

    if node.assignment_id is None or node.assignment_id != attempt.assignment_id:
        raise EpisodeAdmissionError("node execution assignment binding is stale")
    execution_bookkeeping.validate_execution_snapshot(session, attempt, require_current=True)
    _validate_occurrence_identity(session, node.key, attempt, snapshot)
    _validate_proposal(snapshot)
    _validate_lease(attempt, snapshot, as_of=as_of)
    _validate_model_and_verifier_evidence(snapshot)
    _validate_tool_evidence(session, attempt, snapshot)
    return EpisodeAdmissionResult(
        status=EpisodeAdmissionStatus.ADMITTED,
        snapshot=snapshot,
        attempt_id=attempt.id,
        digest=digest,
    )


def validate_child_episode_outcome(
    session: RuntimeSession,
    interaction_id: str,
    turn_index: int,
    outcome: ExecutionEpisodeOutcome,
    *,
    as_of: datetime,
) -> ChildEpisodeAdmissionResult:
    """Validate one child Harness outcome without mutating durable state."""

    snapshot = ExecutionEpisodeOutcome.model_validate_json(outcome.canonical_json())
    interaction = session.durable_interactions.get(interaction_id)
    if interaction is None or interaction.session_id != session.id:
        raise EpisodeAdmissionError(
            f"child interaction {interaction_id!r} is missing from session"
        )
    turn = interaction.turn_by_index(turn_index)
    if turn is None or turn.attempt_id is None or turn.parent_execution_id is None:
        raise EpisodeAdmissionError(
            f"child turn {interaction_id!r}:{turn_index} has no admitted occurrence"
        )
    try:
        parent_attempt, node = execution_bookkeeping.find_attempt_by_id(
            session, turn.parent_execution_id,
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise EpisodeAdmissionError(str(exc)) from exc
    if (
        interaction.assignment_id is None or parent_attempt.assignment_id is None
        or interaction.assignment_id != parent_attempt.assignment_id
        or interaction.id != interaction_id or interaction.node_key != node.key
        or interaction.id != durable_interaction_id(
            session.id, node.key, parent_attempt.assignment_id,
        )
    ):
        raise EpisodeAdmissionError("child interaction assignment binding conflicts")
    digest = snapshot.canonical_digest()
    if turn.admitted_outcome_digest is not None:
        if turn.admitted_outcome_digest != digest or turn.admitted_outcome is None:
            raise EpisodeAdmissionConflictError(
                f"child execution {turn.attempt_id!r} already admitted "
                "a different or incomplete outcome"
            )
        if turn.admitted_outcome.canonical_digest() != digest:
            raise EpisodeAdmissionConflictError(
                f"child execution {turn.attempt_id!r} stored outcome is inconsistent"
            )
        return ChildEpisodeAdmissionResult(
            status=EpisodeAdmissionStatus.DUPLICATE,
            snapshot=ExecutionEpisodeOutcome.model_validate_json(
                turn.admitted_outcome.canonical_json()
            ),
            interaction_id=interaction_id,
            turn_index=turn_index,
            attempt_id=turn.attempt_id,
            parent_attempt_id=turn.parent_execution_id,
            digest=digest,
        )

    if snapshot.session_id != session.id:
        raise EpisodeAdmissionError("child outcome targets a different session")
    if snapshot.node_key != interaction.node_key:
        raise EpisodeAdmissionError("child outcome targets a different node")
    if snapshot.execution_id != turn.attempt_id:
        raise EpisodeAdmissionError("child outcome targets a different attempt")
    if snapshot.harness_id != turn.harness_id:
        raise EpisodeAdmissionError("child outcome harness does not match admission")
    if snapshot.trace_id != turn.trace_id:
        raise EpisodeAdmissionError("child outcome trace does not match admission")
    if session.status in {
        SessionStatus.COMPLETED,
        SessionStatus.FAILED,
        SessionStatus.CANCELLED,
    }:
        raise EpisodeAdmissionError(
            f"child outcome cannot commit while session is {session.status.value}"
        )
    try:
        parent_attempt, node = execution_bookkeeping.find_attempt_by_id(
            session,
            turn.parent_execution_id,
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise EpisodeAdmissionError(str(exc)) from exc
    if node.key != interaction.node_key or parent_attempt.node_key != snapshot.node_key:
        raise EpisodeAdmissionError("child parent execution belongs to a different node")
    if node.assignment_id is None or parent_attempt.assignment_id != node.assignment_id:
        raise EpisodeAdmissionError("child parent assignment binding is stale")
    if node.status is not NodeStatus.RUNNING:
        raise EpisodeAdmissionError("child parent node is not running")
    if parent_attempt.status is not AttemptStatus.RUNNING:
        raise EpisodeAdmissionError("child parent execution is not running")
    if turn.status is not TurnStatus.PENDING:
        raise EpisodeAdmissionError("child turn is not pending")
    if snapshot.lease_token is None:
        raise EpisodeAdmissionError("child outcome requires its turn lease token")
    try:
        turn_lease_bookkeeping.assert_durable_turn_lease(
            turn,
            snapshot.lease_token,
            as_of=as_of,
        )
    except turn_lease_bookkeeping.TurnLeaseError as exc:
        raise EpisodeAdmissionError(str(exc)) from exc
    _validate_child_report_identity(snapshot)
    _validate_proposal(snapshot)
    _validate_model_and_verifier_evidence(snapshot)
    _validate_tool_evidence(session, parent_attempt, snapshot)
    return ChildEpisodeAdmissionResult(
        status=EpisodeAdmissionStatus.ADMITTED,
        snapshot=snapshot,
        interaction_id=interaction_id,
        turn_index=turn_index,
        attempt_id=turn.attempt_id,
        parent_attempt_id=turn.parent_execution_id,
        digest=digest,
    )


def _validate_child_report_identity(outcome: ExecutionEpisodeOutcome) -> None:
    report = outcome.report
    nested_identity = {
        "node_key": (report.node_key, outcome.node_key),
        "execution_id": (report.execution_id, outcome.execution_id),
        "trace_id": (report.trace_id, outcome.trace_id),
        "harness_id": (report.harness_id, outcome.harness_id),
        "lease_token": (report.lease_token, outcome.lease_token),
    }
    mismatched = [
        name for name, (nested, envelope) in nested_identity.items() if nested != envelope
    ]
    if mismatched:
        raise EpisodeAdmissionError(
            "child report identity does not match outcome: " + ", ".join(mismatched)
        )


def _validate_occurrence_identity(
    session: RuntimeSession,
    located_node_key: str,
    attempt: NodeAttempt,
    outcome: ExecutionEpisodeOutcome,
) -> None:
    report = outcome.report
    if attempt.node_spec_snapshot is None or report.agent_id != attempt.node_spec_snapshot.role:
        raise EpisodeAdmissionError("report role differs from the original node execution")
    if located_node_key != outcome.node_key or attempt.node_key != outcome.node_key:
        raise EpisodeAdmissionError(
            f"execution {attempt.id!r} does not belong to node {outcome.node_key!r}"
        )
    node = session.nodes[outcome.node_key]
    latest = node.latest_attempt()
    if latest is None or latest.id != attempt.id:
        raise EpisodeAdmissionError(
            f"execution {attempt.id!r} is not the current attempt for {outcome.node_key!r}"
        )
    if node.status is not NodeStatus.RUNNING:
        raise EpisodeAdmissionError(f"node {outcome.node_key!r} is not running")
    if attempt.status is not AttemptStatus.RUNNING:
        raise EpisodeAdmissionError(f"execution {attempt.id!r} is not running")
    if attempt.harness_id != outcome.harness_id:
        raise EpisodeAdmissionError(
            f"outcome harness_id {outcome.harness_id!r} does not match "
            f"execution harness {attempt.harness_id!r}"
        )
    if attempt.trace_id != outcome.trace_id:
        raise EpisodeAdmissionError(
            f"outcome trace_id {outcome.trace_id!r} does not match "
            f"execution trace {attempt.trace_id!r}"
        )
    nested_identity = {
        "node_key": (report.node_key, outcome.node_key),
        "execution_id": (report.execution_id, outcome.execution_id),
        "trace_id": (report.trace_id, outcome.trace_id),
        "harness_id": (report.harness_id, outcome.harness_id),
        "lease_token": (report.lease_token, outcome.lease_token),
    }
    mismatched = [
        name for name, (nested, envelope) in nested_identity.items() if nested != envelope
    ]
    if mismatched:
        raise EpisodeAdmissionError(
            "report identity does not match outcome envelope: " + ", ".join(mismatched)
        )


def _validate_proposal(outcome: ExecutionEpisodeOutcome) -> None:
    if len(outcome.proposed_transitions) != 1:
        raise EpisodeAdmissionError(
            "outcome must contain exactly one current-node transition proposal"
        )
    proposal = outcome.proposed_transitions[0]
    if proposal.node_key != outcome.node_key:
        raise EpisodeAdmissionError(
            f"proposal targets {proposal.node_key!r}, not {outcome.node_key!r}"
        )
    if (
        outcome.failure is not FailureCategory.NONE
        and proposal.kind is ProposedTransitionKind.COMPLETE
    ):
        raise EpisodeAdmissionError("failed outcome cannot propose COMPLETE")
    if outcome.failure is FailureCategory.NONE and outcome.report.error is not None:
        raise EpisodeAdmissionError("successful outcome cannot contain report.error")
    if outcome.failure is FailureCategory.VERIFICATION_FAILED and not any(
        item.proof_status is VerifierProofStatus.FAILED
        for item in outcome.verifier_evidence
    ):
        raise EpisodeAdmissionError(
            "VERIFICATION_FAILED requires at least one failed verifier result"
        )


def _validate_lease(
    attempt: NodeAttempt,
    outcome: ExecutionEpisodeOutcome,
    *,
    as_of: datetime,
) -> None:
    if attempt.lease_mode is ExecutionLeaseMode.NO_LEASE:
        if outcome.lease_token is not None:
            raise EpisodeAdmissionError("NO_LEASE execution cannot submit a lease token")
        if execution_bookkeeping.has_execution_lease_metadata(attempt):
            raise EpisodeAdmissionError(
                f"NO_LEASE execution {attempt.id!r} contains lease metadata"
            )
        return
    if outcome.lease_token is None:
        raise EpisodeAdmissionError(
            f"LEASED execution {attempt.id!r} requires a lease token"
        )
    try:
        execution_bookkeeping.assert_execution_lease(
            attempt, outcome.lease_token, as_of=as_of
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise EpisodeAdmissionError(str(exc)) from exc


def _validate_model_and_verifier_evidence(
    outcome: ExecutionEpisodeOutcome,
) -> None:
    occurrences: set[tuple[int, int]] = set()
    for fact in outcome.tool_permission_violations:
        occurrence = (fact.model_round_no, fact.call_index)
        if (fact.trace_id != outcome.trace_id or occurrence in occurrences
                or fact.tool_name in fact.allowed_tool_names
                or not any(item.round_no == fact.model_round_no and item.trace_id == fact.trace_id
                           for item in outcome.model_invocations)):
            raise EpisodeAdmissionError("tool permission evidence does not match its model occurrence")
        occurrences.add(occurrence)
    for item in outcome.model_invocations:
        if item.trace_id != outcome.trace_id:
            raise EpisodeAdmissionError(
                f"model evidence trace_id {item.trace_id!r} does not match outcome"
            )
    if outcome.verifier_evidence != outcome.report.verifier_results:
        raise EpisodeAdmissionError(
            "outcome verifier evidence does not match report verifier results"
        )


def _validate_tool_evidence(
    session: RuntimeSession,
    attempt: NodeAttempt,
    outcome: ExecutionEpisodeOutcome,
) -> None:
    validate_tool_result_evidence(
        session, attempt, execution_id=outcome.execution_id,
        node_key=outcome.node_key, trace_id=outcome.trace_id,
        tool_evidence=outcome.tool_evidence,
    )


def validate_tool_result_evidence(
    session: RuntimeSession, attempt: NodeAttempt, *, execution_id: str,
    node_key: str, trace_id: str, tool_evidence: tuple[ToolCallEvidence, ...],
) -> None:
    evidence_request_ids: list[str] = []
    for evidence in tool_evidence:
        if evidence.effect_request_id is None:
            raise EpisodeAdmissionError(
                f"tool call {evidence.tool_call_id!r} has no effect_request_id"
            )
        evidence_request_ids.append(evidence.effect_request_id)
        request = session.effect_requests.get(evidence.effect_request_id)
        if request is None:
            raise EpisodeAdmissionError(
                f"effect request {evidence.effect_request_id!r} is missing"
            )
        request_identity_matches = (
            request.session_id == session.id
            and request.node_key == node_key
            and request.execution_id == execution_id
            and request.assignment_id == attempt.assignment_id
            and request.tool_call_id == evidence.tool_call_id
            and request.tool_name == evidence.tool_name
            and request.round_no == evidence.round_no
        )
        if not request_identity_matches:
            raise EpisodeAdmissionError(
                f"effect request {request.request_id!r} identity does not match evidence"
            )
        if request.trace_id is not None and request.trace_id != trace_id:
            raise EpisodeAdmissionError(
                f"effect request {request.request_id!r} trace does not match outcome"
            )
        required_request_status = (
            EffectRequestStatus.FAILED
            if evidence.is_error
            else EffectRequestStatus.SUCCEEDED
        )
        if request.status is not required_request_status:
            raise EpisodeAdmissionError(
                f"effect request {request.request_id!r} is {request.status.value}, "
                f"not {required_request_status.value}"
            )
        tools = [
            item
            for item in attempt.tool_executions
            if item.effect_request_id == request.request_id
        ]
        if len(tools) != 1:
            raise EpisodeAdmissionError(
                f"effect request {request.request_id!r} must have one ToolExecution"
            )
        tool = tools[0]
        required_tool_status = (
            ToolExecutionStatus.FAILED
            if evidence.is_error
            else ToolExecutionStatus.SUCCEEDED
        )
        tool_identity_matches = (
            tool.node_key == node_key
            and tool.execution_id == execution_id
            and tool.trace_id == trace_id
            and tool.tool_call_id == evidence.tool_call_id
            and tool.tool_name == evidence.tool_name
            and tool.round_no == evidence.round_no
            and tool.status is required_tool_status
            and tool.is_error is evidence.is_error
            and tool.metadata.get("intent_digest") == request.intent_digest
        )
        if not tool_identity_matches:
            raise EpisodeAdmissionError(
                f"ToolExecution for {request.request_id!r} does not match Control history"
            )

    if len(evidence_request_ids) != len(set(evidence_request_ids)):
        raise EpisodeAdmissionError("one effect request cannot authorize multiple tool evidence")
    authoritative_ids = {
        item.request_id
        for item in session.effect_requests.values()
        if item.execution_id == execution_id
    }
    if set(evidence_request_ids) != authoritative_ids:
        raise EpisodeAdmissionError(
            "tool evidence does not exactly cover this execution's effect requests"
        )


__all__ = [
    "ChildEpisodeAdmissionResult",
    "EpisodeAdmissionConflictError",
    "EpisodeAdmissionError",
    "EpisodeAdmissionResult",
    "EpisodeAdmissionStatus",
    "validate_child_episode_outcome",
    "validate_episode_outcome",
]
