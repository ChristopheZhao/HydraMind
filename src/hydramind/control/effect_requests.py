"""Control-owned effect-request contract and lifecycle bookkeeping."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime
from typing import Any

import hydramind.control.session_execution as execution_bookkeeping
from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.interaction_state import durable_interaction_id
from hydramind.control.models import (
    EffectRequest,
    EffectRequestScope,
    NodeAttempt,
    RuntimeSession,
)
from hydramind.control.states import EffectRequestStatus, ToolExecutionStatus
from hydramind.observability.redaction import redact_projection_value, redact_text


class EffectRequestError(RuntimeError):
    """Raised when an effect request violates identity or lifecycle rules."""


def effect_intent_digest(
    tool_name: str,
    arguments: dict[str, Any],
    effect_scope: EffectRequestScope,
) -> str:
    """Hash strict raw JSON intent before redaction without persisting it."""

    name = tool_name.strip()
    if not name:
        raise EffectRequestError("tool name must not be empty")
    payload = {
        "tool_name": name,
        "arguments": _strict_json_value(arguments, path="arguments"),
        "effect_scope": {
            "risk_class": effect_scope.risk_class,
            "side_effect_class": effect_scope.side_effect_class,
            "idempotency_scope": effect_scope.idempotency_scope,
        },
    }
    serialized = json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


def redacted_effect_projection(
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Build the persistence/observability projection independently of identity."""

    projected = redact_projection_value(arguments)
    if not isinstance(projected, dict):
        raise EffectRequestError("effect arguments must produce an object projection")
    return {"tool_name": tool_name, "arguments": projected}


def prepare_effect_request(
    session: RuntimeSession,
    execution_id: str,
    *,
    tool_call_id: str,
    tool_name: str,
    round_no: int,
    arguments: dict[str, Any],
    effect_scope: EffectRequestScope,
    trace_id: str | None,
    request_id: str | None,
    now: datetime,
) -> EffectRequest:
    """Create a new Control id or validate an explicit existing request."""

    attempt = _require_execution(session, execution_id)
    node = session.nodes[attempt.node_key]
    if (
        attempt.assignment_id is None or node.assignment_id != attempt.assignment_id
        or not any(spec.key == attempt.node_key for spec in session.workflow_blueprint.nodes)
    ):
        raise EffectRequestError("effect execution assignment binding is missing or stale")
    digest = effect_intent_digest(tool_name, arguments, effect_scope)
    if request_id is not None:
        existing = _find_request(session, request_id)
        if attempt.node_key != existing.node_key:
            raise EffectRequestError(
                f"effect request {request_id!r} belongs to node "
                f"{existing.node_key!r}, not {attempt.node_key!r}"
            )
        if existing.assignment_id is None or existing.assignment_id != attempt.assignment_id:
            raise EffectRequestError("effect request belongs to a different or unbound assignment")
        if (
            existing.status is EffectRequestStatus.PREPARED
            and existing.execution_id != execution_id
        ):
            raise EffectRequestError(
                f"prepared effect request {request_id!r} belongs to execution "
                f"{existing.execution_id!r}, not {execution_id!r}"
            )
        _assert_intent(existing, digest)
        return existing.model_copy(deep=True)

    require_node_execution_authority(session, attempt.node_key)
    opaque_id = f"effect-req-{uuid.uuid4().hex}"
    request = EffectRequest(
        request_id=opaque_id,
        session_id=session.id,
        node_key=attempt.node_key,
        execution_id=execution_id,
        assignment_id=attempt.assignment_id,
        tool_call_id=tool_call_id,
        tool_name=tool_name.strip(),
        round_no=round_no,
        trace_id=trace_id or attempt.trace_id,
        intent_digest=digest,
        effect_scope=effect_scope,
        redacted_projection=redacted_effect_projection(tool_name.strip(), arguments),
        prepared_at=now,
    )
    session.effect_requests[opaque_id] = request
    session.updated_at = now
    return request.model_copy(deep=True)


def mark_effect_request_dispatched(
    session: RuntimeSession,
    request_id: str,
    *,
    execution_id: str,
    tool_call_id: str,
    intent_digest: str,
    metadata: dict[str, Any] | None,
    now: datetime,
) -> EffectRequest:
    """Atomically project the ToolExecution link and authorize adapter dispatch."""

    request = _find_request(session, request_id)
    _assert_intent(request, intent_digest)
    _assert_request_execution(request, execution_id)
    _assert_request_assignment(session, request, execution_id, require_current=True)
    if request.status is not EffectRequestStatus.PREPARED:
        raise EffectRequestError(
            f"effect request {request_id!r} cannot dispatch from {request.status.value}"
        )
    require_node_execution_authority(session, request.node_key)
    projection = request.redacted_projection.get("arguments", {})
    if not isinstance(projection, dict):
        raise EffectRequestError("effect request redacted arguments must be an object")
    execution_bookkeeping.record_tool_execution_started(
        session,
        execution_id,
        effect_request_id=request_id,
        tool_call_id=tool_call_id,
        tool_name=request.tool_name,
        round_no=request.round_no,
        arguments=projection,
        trace_id=request.trace_id,
        metadata=metadata,
        now=now,
    )
    request.status = EffectRequestStatus.DISPATCHED
    request.dispatched_at = now
    session.updated_at = now
    return request.model_copy(deep=True)


def complete_effect_request(
    session: RuntimeSession,
    request_id: str,
    *,
    execution_id: str,
    tool_call_id: str,
    intent_digest: str,
    is_error: bool,
    result_content: str,
    result_preview: dict[str, Any] | None,
    content_length: int | None,
    error: str | None,
    now: datetime,
) -> EffectRequest:
    """Persist terminal request state and its ToolExecution projection together."""

    request = _find_request(session, request_id)
    _assert_intent(request, intent_digest)
    _assert_request_execution(request, execution_id)
    _assert_request_assignment(session, request, execution_id, require_current=False)
    if request.status is not EffectRequestStatus.DISPATCHED:
        raise EffectRequestError(
            f"effect request {request_id!r} cannot complete from {request.status.value}"
        )
    safe_preview = redact_projection_value(result_preview or {})
    if not isinstance(safe_preview, dict):
        raise EffectRequestError("effect result preview must be an object")
    safe_error = redact_text(error) if error is not None else None
    execution_bookkeeping.record_tool_execution_completed(
        session,
        execution_id,
        effect_request_id=request_id,
        tool_call_id=tool_call_id,
        is_error=is_error,
        result_preview=safe_preview,
        content_length=content_length,
        error=safe_error,
        now=now,
    )
    request.status = (
        EffectRequestStatus.FAILED if is_error else EffectRequestStatus.SUCCEEDED
    )
    request.result_content = result_content
    request.result_preview = safe_preview
    request.content_length = content_length
    request.error = safe_error
    request.finished_at = now
    session.updated_at = now
    return request.model_copy(deep=True)


def get_effect_request(session: RuntimeSession, request_id: str) -> EffectRequest:
    return _find_request(session, request_id).model_copy(deep=True)


def mark_dispatched_requests_unknown(
    session: RuntimeSession,
    execution_ids: set[str],
    *,
    now: datetime,
) -> tuple[EffectRequest, ...]:
    """Persist the unknowable crash outcome; never dispatch or reconcile it."""

    changed: list[EffectRequest] = []
    for request in session.effect_requests.values():
        if request.execution_id not in execution_ids:
            continue
        if request.status is not EffectRequestStatus.DISPATCHED:
            continue
        request.status = EffectRequestStatus.UNKNOWN
        request.error = "effect outcome unknown after execution lease expired"
        request.finished_at = now
        attempt, _ = execution_bookkeeping.find_effect_execution_owner(
            session,
            request.execution_id,
        )
        for tool in attempt.tool_executions:
            if tool.effect_request_id == request.request_id:
                tool.status = ToolExecutionStatus.UNKNOWN
                tool.is_error = None
                tool.error = request.error
                tool.finished_at = now
                break
        changed.append(request.model_copy(deep=True))
    if changed:
        session.updated_at = now
    return tuple(changed)


def _find_request(session: RuntimeSession, request_id: str) -> EffectRequest:
    request = session.effect_requests.get(request_id)
    if request is None or request.request_id != request_id or request.session_id != session.id:
        raise EffectRequestError(
            f"effect request {request_id!r} not found in session {session.id!r}"
        )
    return request


def _require_execution(session: RuntimeSession, execution_id: str) -> NodeAttempt:
    try:
        attempt, _ = execution_bookkeeping.find_effect_execution_owner(
            session,
            execution_id,
        )
    except execution_bookkeeping.ExecutionLeaseError as exc:
        raise EffectRequestError(str(exc)) from exc
    if execution_id != attempt.id:
        interaction = next(
            item for item in session.durable_interactions.values()
            if any(turn.attempt_id == execution_id for turn in item.turns)
        )
        if (
            attempt.assignment_id is None or interaction.assignment_id != attempt.assignment_id
            or interaction.session_id != session.id or interaction.node_key != attempt.node_key
            or interaction.id != durable_interaction_id(
                session.id, attempt.node_key, attempt.assignment_id,
            )
            or session.durable_interactions.get(interaction.id) is not interaction
        ):
            raise EffectRequestError("effect child assignment scope conflicts")
    return attempt


def _assert_request_assignment(
    session: RuntimeSession, request: EffectRequest, execution_id: str, *, require_current: bool,
) -> None:
    owner = _require_execution(session, execution_id)
    node = session.nodes[owner.node_key]
    if (
        request.assignment_id is None or owner.assignment_id is None
        or request.node_key != owner.node_key
        or request.assignment_id != owner.assignment_id
        or (require_current and (
            node.assignment_id != owner.assignment_id
            or not any(spec.key == owner.node_key for spec in session.workflow_blueprint.nodes)
        ))
    ):
        raise EffectRequestError("effect request assignment binding is missing or stale")


def _assert_intent(request: EffectRequest, intent_digest: str) -> None:
    if request.intent_digest != intent_digest:
        raise EffectRequestError(
            f"effect request {request.request_id!r} intent digest mismatch"
        )


def _assert_request_execution(request: EffectRequest, execution_id: str) -> None:
    if request.execution_id != execution_id:
        raise EffectRequestError(
            f"effect request {request.request_id!r} belongs to execution "
            f"{request.execution_id!r}, not {execution_id!r}"
        )


def _strict_json_value(value: Any, *, path: str) -> Any:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        raise EffectRequestError(f"{path} is not canonical JSON: non-finite float")
    if isinstance(value, list):
        return [
            _strict_json_value(item, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise EffectRequestError(
                    f"{path} is not canonical JSON: object key must be a string"
                )
            normalized[key] = _strict_json_value(item, path=f"{path}.{key}")
        return normalized
    raise EffectRequestError(
        f"{path} is not canonical JSON: unsupported {type(value).__name__}"
    )


__all__ = [
    "EffectRequestError",
    "complete_effect_request",
    "effect_intent_digest",
    "get_effect_request",
    "mark_dispatched_requests_unknown",
    "mark_effect_request_dispatched",
    "prepare_effect_request",
    "redacted_effect_projection",
]
