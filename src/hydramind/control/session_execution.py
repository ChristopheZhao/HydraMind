"""Execution bookkeeping helpers for ``SessionService``."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime, timedelta
from typing import Any

from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    ExecutionEpisodeResult,
    ExecutionReceipt,
    ProposedTransitionKind,
)
from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.models import (
    NodeAttempt,
    NodeState,
    RuntimeSession,
    ToolExecution,
    WorkflowNodeSpec,
)
from hydramind.control.states import (
    AttemptStatus,
    EffectRequestStatus,
    ExecutionLeaseMode,
    NodeStatus,
    SessionStatus,
    ToolExecutionStatus,
)
from hydramind.observability.redaction import redact_value


class ExecutionLeaseError(RuntimeError):
    """Raised when node execution lease validation fails."""


def record_tool_execution_started(
    session: RuntimeSession,
    execution_id: str,
    *,
    effect_request_id: str,
    tool_call_id: str,
    tool_name: str,
    round_no: int,
    arguments: dict[str, Any] | None,
    trace_id: str | None,
    metadata: dict[str, Any] | None,
    now: datetime,
    lease_token: str | None = None,
) -> ToolExecution:
    """Record that a tool call started inside a node execution envelope."""

    assert_execution_effect_claim(session, execution_id, lease_token=lease_token, now=now)
    attempt, node = find_effect_execution_owner(session, execution_id)
    require_node_execution_authority(session, node.key)
    spec = attempt.node_spec_snapshot
    if (execution_id == attempt.id and spec is not None
            and spec.config.get("execution_mode") == "subagent"
            and tool_name not in execution_tool_names(spec)):
        raise ExecutionLeaseError("raw tool start is outside the admitted Agent permissions")
    request = session.effect_requests.get(effect_request_id)
    if (request is None or request.session_id != session.id or request.node_key != node.key
            or request.execution_id != execution_id or request.assignment_id != attempt.assignment_id
            or request.tool_call_id != tool_call_id or request.tool_name != tool_name
            or request.round_no != round_no or request.status is not EffectRequestStatus.PREPARED
            or request.trace_id != (trace_id or attempt.trace_id)):
        raise ExecutionLeaseError("raw tool start lacks its exact prepared Control request")
    metadata = {**(metadata or {}), "intent_digest": request.intent_digest}
    tool = find_tool_execution(attempt, effect_request_id)
    redacted_arguments = redact_value(arguments or {})
    if not isinstance(redacted_arguments, dict):
        redacted_arguments = {"value": redacted_arguments}
    if tool is None:
        tool = ToolExecution(
            effect_request_id=effect_request_id,
            node_key=node.key,
            execution_id=execution_id,
            trace_id=trace_id or attempt.trace_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            round_no=round_no,
            arguments=redacted_arguments,
            started_at=now,
            metadata=dict(metadata or {}),
        )
        attempt.tool_executions.append(tool)
    else:
        tool.tool_call_id = tool_call_id
        tool.tool_name = tool_name
        tool.round_no = round_no
        tool.arguments = redacted_arguments
        tool.trace_id = trace_id or attempt.trace_id
        if metadata:
            tool.metadata = {**tool.metadata, **metadata}
        if tool.status is ToolExecutionStatus.STARTED:
            tool.started_at = tool.started_at or now
    node.updated_at = now
    session.updated_at = now
    return tool.model_copy(deep=True)


def record_tool_execution_completed(
    session: RuntimeSession,
    execution_id: str,
    *,
    owner_execution_id: str,
    effect_request_id: str,
    tool_call_id: str,
    is_error: bool,
    result_preview: dict[str, Any] | None,
    content_length: int | None,
    error: str | None,
    now: datetime,
) -> ToolExecution:
    """Record a tool result under the control-owned node execution."""

    attempt, node = find_attempt_by_id(session, owner_execution_id)
    tool = find_tool_execution(attempt, effect_request_id)
    if tool is None:
        raise ExecutionLeaseError(
            f"effect request {effect_request_id!r} not found in execution "
            f"{execution_id!r}"
        )
    if tool.execution_id != execution_id or tool.node_key != node.key or tool.tool_call_id != tool_call_id:
        raise ExecutionLeaseError(
            f"effect request {effect_request_id!r} was dispatched as tool call "
            f"{tool.tool_call_id!r}, not {tool_call_id!r}"
        )
    tool.status = (
        ToolExecutionStatus.FAILED
        if is_error
        else ToolExecutionStatus.SUCCEEDED
    )
    tool.is_error = is_error
    tool.result_preview = dict(result_preview or {})
    tool.content_length = content_length
    tool.error = error
    tool.finished_at = now
    node.updated_at = now
    session.updated_at = now
    return tool.model_copy(deep=True)


def grant_execution_lease(
    session: RuntimeSession,
    node_key: str,
    execution_id: str,
    *,
    owner: str,
    ttl_seconds: int,
    lease_token: str | None,
    now: datetime,
) -> NodeAttempt:
    attempt, node = find_attempt_by_id(session, execution_id)
    require_node_execution_authority(session, node.key)
    validate_execution_snapshot(session, attempt, require_current=True)
    if attempt.node_key != node_key:
        raise ExecutionLeaseError(
            f"execution {execution_id!r} belongs to node {attempt.node_key!r}"
        )
    if attempt.status is not AttemptStatus.RUNNING:
        raise ExecutionLeaseError(f"execution {execution_id!r} is not running")
    if attempt.lease_mode is not ExecutionLeaseMode.LEASED:
        raise ExecutionLeaseError(
            f"execution {execution_id!r} was registered as NO_LEASE"
        )
    owner_value = owner.strip()
    if not owner_value:
        raise ExecutionLeaseError("execution lease owner must not be empty")
    if is_execution_lease_live(attempt, as_of=now):
        raise ExecutionLeaseError(
            f"execution {execution_id!r} already has a live lease"
        )
    token = lease_token or f"lease-{uuid.uuid4().hex[:24]}"
    if not token.strip():
        raise ExecutionLeaseError("execution lease token must not be empty")
    attempt.lease_token = token
    attempt.lease_owner = owner_value
    attempt.last_heartbeat_at = now
    attempt.lease_expires_at = now + lease_ttl(ttl_seconds)
    node.updated_at = now
    session.updated_at = now
    return attempt


def assert_execution_lease(
    attempt: NodeAttempt,
    lease_token: str,
    *,
    as_of: datetime,
    allow_expired: bool = False,
) -> None:
    token = lease_token.strip()
    if not token:
        raise ExecutionLeaseError("execution lease token must not be empty")
    if not attempt.lease_token or not attempt.lease_owner:
        raise ExecutionLeaseError(
            f"execution {attempt.id!r} does not have an active lease"
        )
    if attempt.lease_token != token:
        raise ExecutionLeaseError(f"execution {attempt.id!r} lease token mismatch")
    if attempt.status is not AttemptStatus.RUNNING:
        raise ExecutionLeaseError(f"execution {attempt.id!r} is not running")
    if not allow_expired and not is_execution_lease_live(attempt, as_of=as_of):
        raise ExecutionLeaseError(f"execution {attempt.id!r} lease expired")


def heartbeat_execution_lease(
    session: RuntimeSession,
    execution_id: str,
    *,
    lease_token: str,
    ttl_seconds: int,
    now: datetime,
) -> NodeAttempt:
    attempt, node = find_attempt_by_id(session, execution_id)
    assert_execution_lease(attempt, lease_token, as_of=now)
    attempt.last_heartbeat_at = now
    attempt.lease_expires_at = now + lease_ttl(ttl_seconds)
    node.updated_at = now
    session.updated_at = now
    return attempt


def release_execution_lease(
    session: RuntimeSession,
    execution_id: str,
    *,
    lease_token: str,
    now: datetime,
) -> tuple[NodeAttempt, str | None]:
    attempt, node = find_attempt_by_id(session, execution_id)
    assert_execution_lease(
        attempt,
        lease_token,
        as_of=now,
        allow_expired=True,
    )
    owner = attempt.lease_owner
    clear_execution_lease(attempt)
    node.updated_at = now
    session.updated_at = now
    return attempt, owner


def find_attempt_by_id(
    session: RuntimeSession,
    execution_id: str,
) -> tuple[NodeAttempt, NodeState]:
    for node in session.nodes.values():
        for attempt in node.attempts:
            if attempt.id == execution_id:
                return attempt, node
    raise ExecutionLeaseError(f"execution {execution_id!r} not found")


def find_effect_execution_owner(
    session: RuntimeSession,
    execution_id: str,
) -> tuple[NodeAttempt, NodeState]:
    """Locate the node-attempt ledger that owns a node or child tool occurrence."""

    try:
        return find_attempt_by_id(session, execution_id)
    except ExecutionLeaseError:
        pass
    matches = [
        (interaction, turn)
        for interaction in session.durable_interactions.values()
        for turn in interaction.turns
        if turn.attempt_id == execution_id
    ]
    if len(matches) != 1:
        raise ExecutionLeaseError(f"execution {execution_id!r} not found")
    interaction, turn = matches[0]
    if turn.parent_execution_id is None:
        raise ExecutionLeaseError(
            f"child execution {execution_id!r} has no parent execution"
        )
    parent, node = find_attempt_by_id(session, turn.parent_execution_id)
    if interaction.node_key != node.key or parent.node_key != node.key:
        raise ExecutionLeaseError(
            f"child execution {execution_id!r} parent/node binding is inconsistent"
        )
    return parent, node


def find_tool_execution(
    attempt: NodeAttempt,
    effect_request_id: str,
) -> ToolExecution | None:
    for tool in attempt.tool_executions:
        if tool.effect_request_id == effect_request_id:
            return tool
    return None


def is_execution_lease_live(
    attempt: NodeAttempt,
    *,
    as_of: datetime,
) -> bool:
    if not attempt.lease_token or not attempt.lease_owner:
        return False
    if attempt.lease_expires_at is None:
        return False
    return attempt.lease_expires_at > as_of


def has_execution_lease_metadata(attempt: NodeAttempt) -> bool:
    return bool(
        attempt.lease_token
        or attempt.lease_owner
        or attempt.lease_expires_at is not None
    )


def clear_execution_lease(attempt: NodeAttempt) -> None:
    attempt.lease_token = None
    attempt.lease_owner = None
    attempt.last_heartbeat_at = None
    attempt.lease_expires_at = None


def clear_session_execution_leases(session: RuntimeSession) -> None:
    for node in session.nodes.values():
        for attempt in node.attempts:
            clear_execution_lease(attempt)


def lease_ttl(ttl_seconds: int) -> timedelta:
    if ttl_seconds <= 0:
        raise ExecutionLeaseError("execution lease ttl_seconds must be positive")
    return timedelta(seconds=ttl_seconds)


def execution_request_digest(payload: dict[str, Any]) -> str:
    """Hash strict effective Agent input, excluding host callbacks and coordinates."""

    required = {"agent", "messages", "model_role", "model_hint", "max_tokens", "tools"}
    if not required <= payload.keys() or payload.keys() - required - {"metadata"}:
        raise ExecutionLeaseError("execution request has missing or unsupported fields")
    def strict(value: Any) -> None:
        if value is None or isinstance(value, (str, bool, int)):
            return
        if isinstance(value, float) and math.isfinite(value):
            return
        if isinstance(value, list):
            for item in value:
                strict(item)
            return
        if isinstance(value, dict) and all(isinstance(k, str) for k in value):
            for item in value.values():
                strict(item)
            return
        raise ExecutionLeaseError("execution request must contain strict JSON values")
    strict(payload)
    text = json.dumps(payload, allow_nan=False, ensure_ascii=True,
                      separators=(",", ":"), sort_keys=True)
    return f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


def validate_execution_snapshot(
    session: RuntimeSession, attempt: NodeAttempt, *, require_current: bool,
) -> None:
    from hydramind.control.episode_checks import node_spec_digest

    spec = attempt.node_spec_snapshot
    if (spec is None or spec.key != attempt.node_key
            or node_spec_digest(spec) != attempt.node_spec_digest):
        raise ExecutionLeaseError("execution original spec snapshot is missing or corrupt")
    if spec.config.get("execution_mode") == "subagent" and (
        attempt.request_digest is None or attempt.lease_mode is not ExecutionLeaseMode.LEASED
        or not attempt.trace_id
    ):
        raise ExecutionLeaseError("SUBAGENT execution request or leased source is missing")
    node = session.nodes.get(attempt.node_key)
    if node is None or attempt.assignment_id is None:
        raise ExecutionLeaseError("execution assignment source is missing")
    if require_current and not any(spec.key == node.key for spec in session.workflow_blueprint.nodes):
        raise ExecutionLeaseError("execution assignment is no longer in the admitted workflow")
    if require_current and (
        node.assignment_id != attempt.assignment_id
        or node.latest_attempt() is not attempt
        or node_spec_digest(session.workflow_blueprint.node_spec(node.key)) != attempt.node_spec_digest
    ):
        raise ExecutionLeaseError("execution assignment or original spec is stale")



def execution_tool_names(spec: WorkflowNodeSpec) -> tuple[str, ...]:
    """Resolve the admitted actor subset; an empty actor declaration inherits node tools."""

    from hydramind.mas import AgentSpec

    allowed = tuple(spec.config.get("tools", ()))
    configured = spec.config.get("mas_agent")
    if configured is None:
        return allowed
    actor = AgentSpec.model_validate(configured)
    if actor.role != spec.role or any(name not in allowed for name in actor.tools):
        raise ExecutionLeaseError("Agent role or tool subset conflicts with the admitted node")
    return actor.tools or allowed

def validate_execution_request(
    session: RuntimeSession, attempt: NodeAttempt, payload: dict[str, Any],
) -> None:
    from hydramind.harness.base import Message, ModelHint, ToolSpec
    from hydramind.mas import AgentSpec

    validate_execution_snapshot(session, attempt, require_current=True)
    digest = execution_request_digest(payload)
    if attempt.request_digest != digest:
        raise ExecutionLeaseError("execution request digest mismatch")
    spec = attempt.node_spec_snapshot
    assert spec is not None
    if spec.config.get("execution_mode") != "subagent":
        raise ExecutionLeaseError("single-Agent request admission requires SUBAGENT mode")
    try:
        agent = AgentSpec.model_validate(payload["agent"])
        messages = tuple(Message.model_validate(v) for v in payload["messages"])
        tools = tuple(ToolSpec.model_validate(v) for v in payload["tools"])
        ModelHint(payload["model_hint"])
    except (TypeError, ValueError) as exc:
        raise ExecutionLeaseError("invalid effective execution request") from exc
    configured = spec.config.get("mas_agent")
    actor = spec.role if configured is None else AgentSpec.model_validate(configured).id
    if (agent.id != actor or agent.role != spec.role or payload["model_role"] != spec.role
            or (configured is not None and AgentSpec.model_validate(configured).role != spec.role)):
        raise ExecutionLeaseError("execution actor or model role conflicts with admitted spec")
    allowed = set(execution_tool_names(spec))
    declared_actor = None if configured is None else AgentSpec.model_validate(configured)
    if (agent.tools != tuple(v.name for v in tools) or any(v.name not in allowed for v in tools)
            or (declared_actor is not None and declared_actor.tools
                and tuple(v.name for v in tools) != declared_actor.tools)):
        raise ExecutionLeaseError("execution tools conflict with admitted permissions")
    if configured is not None:
        instructions = AgentSpec.model_validate(configured).instructions
        if instructions and agent.instructions != instructions:
            raise ExecutionLeaseError("execution instructions conflict with admitted agent")
    if not messages:
        raise ExecutionLeaseError("execution request messages are empty")


def validated_execution_receipt(
    session: RuntimeSession, attempt: NodeAttempt, *, require_current: bool,
) -> ExecutionReceipt:
    from hydramind.control.episode_admission import validate_tool_result_evidence

    validate_execution_snapshot(session, attempt, require_current=require_current)
    receipt = attempt.episode_receipt
    if receipt is None or attempt.episode_receipt_digest is None:
        raise ExecutionLeaseError("execution receipt or expected digest is missing")
    if receipt.canonical_digest() != attempt.episode_receipt_digest:
        raise ExecutionLeaseError("execution receipt digest mismatch")
    if (attempt.request_digest is None or receipt.request_digest != attempt.request_digest
            or receipt.trace.session_id != session.id
            or receipt.trace.node_key != attempt.node_key
            or receipt.trace.execution_id != attempt.id
            or receipt.trace.assignment_id != attempt.assignment_id
            or receipt.trace.trace_id != attempt.trace_id
            or receipt.result.harness_id != attempt.harness_id):
        raise ExecutionLeaseError("execution receipt source binding conflicts")
    validate_result_evidence(session, attempt, receipt.result)
    validate_tool_result_evidence(session, attempt, execution_id=attempt.id,
                                  node_key=attempt.node_key, trace_id=receipt.trace.trace_id,
                                  tool_evidence=receipt.result.tool_evidence)
    return receipt.model_copy(deep=True)


def validate_result_evidence(
    session: RuntimeSession, attempt: NodeAttempt, result: ExecutionEpisodeResult,
) -> None:
    if result.harness_id != attempt.harness_id:
        raise ExecutionLeaseError("Harness result does not match execution")
    for invocation in result.model_invocations:
        if invocation.trace_id != attempt.trace_id:
            raise ExecutionLeaseError("model evidence trace conflicts with execution")
    occurrences: set[tuple[int, int]] = set()
    for fact in result.tool_permission_violations:
        occurrence = fact.model_round_no, fact.call_index
        if (occurrence in occurrences or fact.trace_id != attempt.trace_id
                or fact.tool_name in fact.allowed_tool_names
                or not any(v.round_no == fact.model_round_no for v in result.model_invocations)):
            raise ExecutionLeaseError("permission evidence conflicts with model occurrence")
        occurrences.add(occurrence)



def assert_node_agent_execution_claim(
    session: RuntimeSession, attempt: NodeAttempt, *, lease_token: str | None,
    as_of: datetime | None = None,
) -> None:
    """Fence a fresh actual Agent call before spawning or entering its Harness."""

    from datetime import UTC

    validate_execution_snapshot(session, attempt, require_current=True)
    spec = attempt.node_spec_snapshot
    assert spec is not None
    node = session.nodes[attempt.node_key]
    if (spec.config.get("execution_mode") != "subagent"
            or session.status not in {SessionStatus.RUNNING, SessionStatus.RESUMING}
            or node.status is not NodeStatus.RUNNING or attempt.status is not AttemptStatus.RUNNING
            or attempt.admitted_outcome is not None or attempt.committed_gate_result is not None
            or attempt.transition_authorizations):
        raise ExecutionLeaseError("fresh Agent call is not admitted by the current running SUBAGENT")
    if attempt.episode_receipt is not None or attempt.episode_receipt_digest is not None:
        validated_execution_receipt(session, attempt, require_current=True)
        raise ExecutionLeaseError("execution already has its Harness result")
    assert_execution_lease(attempt, lease_token or "", as_of=as_of or datetime.now(UTC))

def assert_execution_effect_claim(
    session: RuntimeSession, execution_id: str, *, lease_token: str | None, now: datetime,
) -> None:
    attempt, node = find_effect_execution_owner(session, execution_id)
    if not any(spec.key == node.key for spec in session.workflow_blueprint.nodes):
        raise ExecutionLeaseError("effect assignment is no longer in the admitted workflow")
    require_node_execution_authority(session, node.key)
    if execution_id != attempt.id:
        spec = session.workflow_blueprint.node_spec(node.key)
        if spec.config.get("execution_mode") != "team" or spec.config.get("mas_team") is None:
            raise ExecutionLeaseError("old child effects are reserved for declared TEAM execution")
        return
    validate_execution_snapshot(session, attempt, require_current=True)
    if (session.status not in {SessionStatus.RUNNING, SessionStatus.RESUMING}
            or node.status is not NodeStatus.RUNNING
            or attempt.status is not AttemptStatus.RUNNING
            or node.latest_attempt() is not attempt
            or node.assignment_id != attempt.assignment_id):
        raise ExecutionLeaseError("effect execution is not the current running attempt")
    if attempt.episode_receipt is not None or attempt.episode_receipt_digest is not None:
        validated_execution_receipt(session, attempt, require_current=True)
        raise ExecutionLeaseError("Harness receipt forbids further Agent effects")
    if attempt.lease_mode is ExecutionLeaseMode.LEASED:
        assert_execution_lease(attempt, lease_token or "", as_of=now)
    elif lease_token is not None:
        raise ExecutionLeaseError("NO_LEASE execution cannot use a token")


def committed_execution_facts(
    session: RuntimeSession, execution_id: str, *, require_authorized: bool = False,
) -> ExecutionEpisodeOutcome:
    from hydramind.control.gate_contracts import EpisodeGateSubject, GateDisposition, GateResult
    from hydramind.control.gate_routes import GateRoute, decision_refusal, gate_route
    from hydramind.control.models import TransitionAuthorizationScope, TransitionAuthorizationSource
    from hydramind.control.states import NodeResolution, OrchestratorDecisionKind
    from hydramind.control.verifier_contracts import validate_execution_proof_sources

    attempt, node = find_attempt_by_id(session, execution_id)
    validate_execution_snapshot(session, attempt, require_current=False)
    spec = attempt.node_spec_snapshot
    assert spec is not None
    outcome, gate = attempt.admitted_outcome, attempt.committed_gate_result
    if (outcome is None or gate is None or attempt.admitted_outcome_digest is None
            or outcome.canonical_digest() != attempt.admitted_outcome_digest
            or outcome.session_id != session.id or outcome.node_key != node.key
            or outcome.execution_id != attempt.id or outcome.trace_id != attempt.trace_id
            or outcome.harness_id != attempt.harness_id or not attempt.transition_authorizations):
        raise ExecutionLeaseError("execution final facts are missing or corrupt")
    try:
        gate = GateResult.model_validate_json(gate.model_dump_json())
    except ValueError as exc:
        raise ExecutionLeaseError("execution Gate contains invalid check or disposition facts") from exc
    if (outcome.report.agent_id != spec.role or outcome.report.node_key != node.key
            or outcome.report.execution_id != attempt.id or outcome.report.trace_id != attempt.trace_id
            or outcome.report.harness_id != attempt.harness_id
            or outcome.report.lease_token != outcome.lease_token):
        raise ExecutionLeaseError("execution report identity conflicts with its original occurrence")
    subject = gate.subject
    if (not isinstance(subject, EpisodeGateSubject)
            or subject.session_id != session.id or subject.node_key != node.key
            or subject.execution_id != attempt.id or subject.trace_id != attempt.trace_id
            or subject.outcome_digest != attempt.admitted_outcome_digest
            or len(outcome.proposed_transitions) != 1
            or subject.proposal != outcome.proposed_transitions[0]
            or gate.proposal_digest != subject.proposal.canonical_digest()
            or gate.gate_policy != spec.gate_policy):
        raise ExecutionLeaseError("execution Gate source binding conflicts")
    if spec.config.get("execution_mode") == "subagent":
        receipt = validated_execution_receipt(session, attempt, require_current=False)
        validate_outcome_receipt(attempt, outcome, receipt)
    if outcome.verifier_evidence != outcome.report.verifier_results:
        raise ExecutionLeaseError("execution report proof binding conflicts")
    validate_execution_proof_sources(
        spec, outcome, gate,
        allow_unverifiable=(not require_authorized
                            and gate_route(gate, session.orchestration) is GateRoute.UNVERIFIABLE),
    )
    authorizations = attempt.transition_authorizations
    if (authorizations[0].source is not TransitionAuthorizationSource.GATE_RESULT
            or sum(v.source is TransitionAuthorizationSource.GATE_RESULT for v in authorizations) != 1
            or len(authorizations) > 2):
        raise ExecutionLeaseError("execution authorization chain has duplicate or missing sources")
    authorized = gate.disposition is GateDisposition.AUTHORIZE_PROPOSAL
    for auth in authorizations:
        if (auth.outcome_digest != attempt.admitted_outcome_digest
                or auth.gate_result_id != gate.id or auth.execution_id != attempt.id
                or auth.node_key != node.key or auth.session_id != session.id
                or auth.proposal_digest != gate.proposal_digest
                or auth.scope is not TransitionAuthorizationScope.NODE):
            raise ExecutionLeaseError("execution authorization binding conflicts")
        if auth.source is TransitionAuthorizationSource.GATE_RESULT:
            if auth.decision_id is not None:
                raise ExecutionLeaseError("Gate authorization cannot name a decision")
        elif auth.source is TransitionAuthorizationSource.DECISION:
            facts = [v for v in session.decisions if v.id == auth.decision_id]
            stops = [v for v in node.gates if v.id == gate.id]
            if len(facts) != 1 or len(stops) != 1:
                raise ExecutionLeaseError("execution disposition source is missing")
            fact = facts[0]
            route = gate_route(gate, session.orchestration)
            if (fact.gate_id != gate.id or fact.node_key != node.key
                    or fact.proposal_digest != gate.proposal_digest
                    or fact.route is not route or fact.resolution is None
                    or fact.kind not in {OrchestratorDecisionKind.NO_CHANGE, OrchestratorDecisionKind.REVISE}
                    or stops[0].result != gate
                    or decision_refusal(gate, route, actor_kind=fact.actor_kind,
                                        resolution=fact.resolution, accepted_checks=fact.accepted_checks) is not None):
                raise ExecutionLeaseError("execution disposition binding conflicts")
            if fact.resolution is NodeResolution.ACCEPT:
                authorized = True
    if require_authorized and (not authorized or attempt.status is not AttemptStatus.SUCCEEDED
                               or outcome.proposed_transitions[0].kind is not ProposedTransitionKind.COMPLETE):
        raise ExecutionLeaseError("execution result was not authorized for downstream delivery")
    return ExecutionEpisodeOutcome.model_validate_json(outcome.canonical_json())


def validate_outcome_receipt(
    attempt: NodeAttempt, outcome: ExecutionEpisodeOutcome, receipt: ExecutionReceipt,
) -> None:
    from hydramind.control.episode_contracts import (
        FailureCategory,
        ProposedStateTransition,
        ProposedTransitionKind,
    )

    result = receipt.result
    text = outcome.report.output.get("text")
    expected_final = text if isinstance(text, str) else None
    if (outcome.failure is not FailureCategory.NONE
            or outcome.proposed_transitions != (ProposedStateTransition(
                node_key=attempt.node_key, kind=ProposedTransitionKind.COMPLETE,
            ),)
            or outcome.recovery_signals or outcome.final_result != expected_final):
        raise ExecutionLeaseError("final outcome proposal does not match its completed Harness result")
    if result.invocation.tool_calls and outcome.report.output.get("unexecuted_tool_calls") != [
        call.model_dump(mode="json") for call in result.invocation.tool_calls
    ]:
        raise ExecutionLeaseError("final report omits its unexecuted model calls")
    if (outcome.source_receipt_digest != attempt.episode_receipt_digest
            or outcome.model_invocations != result.model_invocations
            or outcome.tool_evidence != result.tool_evidence
            or outcome.tool_permission_violations != result.tool_permission_violations
            or outcome.trace_event_refs != result.trace_event_refs):
        raise ExecutionLeaseError("final outcome does not preserve its Harness receipt source")


def same_claim_heartbeat_update(
    expected: RuntimeSession, current: RuntimeSession, *, execution_id: str,
    lease_token: str | None, as_of: datetime,
) -> bool:
    """Recognize only monotone heartbeats of the exact claim evaluated by Gate."""

    if current.id != expected.id or current.version <= expected.version:
        return False
    try:
        old, old_node = find_attempt_by_id(expected, execution_id)
        new, new_node = find_attempt_by_id(current, execution_id)
    except ExecutionLeaseError:
        return False
    if (old.node_spec_snapshot is None
            or (old.node_spec_snapshot.config.get("execution_mode") == "subagent"
                and (old.episode_receipt is None or new.episode_receipt is None))
            or old.status is not AttemptStatus.RUNNING or new.status is not AttemptStatus.RUNNING
            or old.lease_mode is not ExecutionLeaseMode.LEASED or new.lease_mode is not ExecutionLeaseMode.LEASED
            or not lease_token or old.lease_token != lease_token or new.lease_token != lease_token
            or not old.lease_owner or new.lease_owner != old.lease_owner
            or not is_execution_lease_live(new, as_of=as_of)
            or old.last_heartbeat_at is None or new.last_heartbeat_at is None
            or old.lease_expires_at is None or new.lease_expires_at is None
            or new.last_heartbeat_at <= old.last_heartbeat_at or new.last_heartbeat_at > as_of
            or new.lease_expires_at < old.lease_expires_at
            or new.lease_expires_at <= new.last_heartbeat_at
            or current.updated_at < expected.updated_at or new_node.updated_at < old_node.updated_at):
        return False
    old_payload, new_payload = expected.model_dump(mode="json"), current.model_dump(mode="json")
    for payload, node in ((old_payload, old_node), (new_payload, new_node)):
        payload.pop("version")
        payload.pop("updated_at")
        node_payload = payload["nodes"][node.key]
        node_payload.pop("updated_at")
        attempt_payload = next(item for item in node_payload["attempts"] if item["id"] == execution_id)
        attempt_payload.pop("last_heartbeat_at")
        attempt_payload.pop("lease_expires_at")
    return bool(old_payload == new_payload)


def agent_execution_observation_facts(
    session: RuntimeSession, execution_id: str,
) -> tuple[ExecutionEpisodeOutcome, bool] | None:
    """Project completed Agent output for observation without granting delivery authority."""

    from hydramind.control.episode_contracts import FailureCategory, ProposedTransitionKind
    from hydramind.control.gate_contracts import CheckCategory, CheckStatus, GateDisposition

    attempt, _ = find_attempt_by_id(session, execution_id)
    validate_execution_snapshot(session, attempt, require_current=False)
    spec = attempt.node_spec_snapshot
    assert spec is not None
    if spec.config.get("execution_mode") != "subagent":
        return None
    outcome = committed_execution_facts(session, execution_id, require_authorized=False)
    gate = attempt.committed_gate_result
    assert gate is not None
    if (outcome.failure is not FailureCategory.NONE or len(outcome.proposed_transitions) != 1
            or outcome.proposed_transitions[0].kind is not ProposedTransitionKind.COMPLETE
            or any(fact.category is CheckCategory.LEGALITY and fact.status is not CheckStatus.PASSED
                   for fact in gate.evaluator_results)):
        return None
    return outcome, gate.disposition is GateDisposition.AUTHORIZE_PROPOSAL
