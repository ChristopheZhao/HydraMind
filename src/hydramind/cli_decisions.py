"""`hydramind decision` subcommand: list stops and submit human decisions.

A decision is written by Control (ADR-0015 D3); this runtime layer only
re-enqueues the session afterwards, so Control never knows the queue.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from hydramind.cli_queue import (
    build_cli_queue_adapter,
    queue_config_error,
    queue_publish_payload,
)
from hydramind.control import (
    ControlPlane,
    DecisionActorKind,
    DecisionRefusedError,
    GateRoute,
    HumanDecision,
    NodeResolution,
    RuntimeDecision,
    SessionService,
    SessionStatus,
    SessionStore,
)
from hydramind.control.gate_contracts import CheckStatus
from hydramind.control.gate_routes import allowed_dispositions, failed_delivery_checks
from hydramind.control.session_service import SessionNotFoundError
from hydramind.queue import QueueAdapter, QueueMessage
from hydramind.runtime import create_session_store

_TERMINAL = {SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED}


@dataclass(frozen=True)
class DecisionSubmission:
    decision: RuntimeDecision
    message: QueueMessage | None


def register_decision_command(
    subparsers: Any,
    add_queue_arguments: Callable[[argparse.ArgumentParser], None],
) -> None:
    decision = subparsers.add_parser(
        "decision", help="list stops awaiting a decision or submit a human decision"
    )
    decision_sub = decision.add_subparsers(dest="decision_command", required=True)
    listing = decision_sub.add_parser("list", help="list undecided stops")
    _add_store_arguments(listing)
    listing.add_argument("--session-id", default=None, help="only this session")
    submit = decision_sub.add_parser("submit", help="submit one human decision")
    _add_store_arguments(submit)
    submit.add_argument("--session-id", required=True)
    submit.add_argument("--gate-id", required=True)
    submit.add_argument(
        "--resolution",
        required=True,
        # Whatever some route row lets a human do; the stop's own row decides.
        choices=tuple(
            item.value
            for item in NodeResolution
            if any(item in allowed_dispositions(route, DecisionActorKind.HUMAN) for route in GateRoute)
        ),
    )
    submit.add_argument(
        "--accept-check",
        action="append",
        default=[],
        metavar="CHECK_ID",
        help="failed delivery check an accept names; repeat for each",
    )
    submit.add_argument("--actor", required=True, help="who decides")
    submit.add_argument("--reason", default="")
    submit.add_argument("--decision-id", default=None, help="idempotency id")
    add_queue_arguments(submit)


def _add_store_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--session-store",
        default="sqlite",
        choices=("memory", "sqlite"),
        help="session store backend",
    )
    parser.add_argument("--store-path", default=None, help="SQLite database path")


def run_decision(args: argparse.Namespace) -> int:
    store = create_session_store(args.session_store, args.store_path)
    control = ControlPlane(SessionService(store))
    if args.decision_command == "list":
        stops = asyncio.run(list_stops(control, store, args.session_id))
        print(json.dumps({"stops": stops}))
        return 0
    queue_error = queue_config_error(args)
    if queue_error is not None:
        print(json.dumps(queue_error))
        return 2
    return asyncio.run(_submit(control, args))


async def list_stops(
    control: ControlPlane,
    store: SessionStore,
    session_id: str | None,
) -> list[dict[str, Any]]:
    session_ids = [session_id] if session_id else await store.all_ids()
    stops: list[dict[str, Any]] = []
    for item in session_ids:
        for stop in await control.pending_stops(item):
            stops.append(_stop_payload(stop))
    return stops


def _stop_payload(stop: RuntimeDecision) -> dict[str, Any]:
    gate, route = stop.gate, stop.gate_route
    if gate is None or route is None:
        raise RuntimeError("a pending stop carries its gate and route row")
    human = allowed_dispositions(route, DecisionActorKind.HUMAN)
    orchestrator = allowed_dispositions(route, DecisionActorKind.ORCHESTRATOR)
    return {
        "session_id": stop.session_id,
        "node_key": stop.node_key,
        "gate_id": gate.id,
        "route": route.value,
        "awaiting": "human" if human else "orchestrator" if orchestrator else "none",
        "facts": [
            {
                "check_id": fact.evaluator_ref,
                "category": fact.category.value,
                "status": fact.status.value,
                "reason_code": fact.reason_code,
            }
            for fact in gate.result.evaluator_results
            if fact.status is not CheckStatus.PASSED
        ],
        "human_resolutions": [item.value for item in human],
        "accept_must_name": (
            list(failed_delivery_checks(gate.result))
            if NodeResolution.ACCEPT in human
            else []
        ),
    }


async def submit_and_enqueue(
    control: ControlPlane,
    session_id: str,
    decision: HumanDecision,
    queue: QueueAdapter | None,
) -> DecisionSubmission:
    """Submit through Control, then re-enqueue a session that can still run."""

    applied = await control.submit_decision(session_id, decision)
    if queue is None or applied.session_status in _TERMINAL:
        return DecisionSubmission(decision=applied, message=None)
    return DecisionSubmission(decision=applied, message=await queue.enqueue(session_id))


async def _submit(control: ControlPlane, args: argparse.Namespace) -> int:
    fields: dict[str, Any] = {
        "gate_id": args.gate_id,
        "resolution": NodeResolution(args.resolution),
        "accepted_checks": tuple(args.accept_check),
        "actor": args.actor,
        "reason": args.reason,
    }
    if args.decision_id:
        fields["decision_id"] = args.decision_id
    decision = HumanDecision(**fields)
    queue = build_cli_queue_adapter(args)
    try:
        submitted = await submit_and_enqueue(control, args.session_id, decision, queue)
    except (DecisionRefusedError, SessionNotFoundError) as exc:
        print(json.dumps({"ok": False, "reason": type(exc).__name__, "message": str(exc)}))
        return 1
    finally:
        if queue is not None:
            await queue.close()
    applied = submitted.decision
    payload: dict[str, Any] = {
        "ok": True,
        "session_id": applied.session_id,
        "decision_id": applied.decision_id,
        "duplicate": applied.duplicate,
        "session_status": applied.session_status.value if applied.session_status else None,
        "node_key": applied.node_key,
        "node_status": applied.node_status.value,
        "enqueued": submitted.message is not None,
    }
    if submitted.message is not None and queue is not None:
        payload["queue"] = queue_publish_payload(args, queue, submitted.message)
    elif applied.session_status not in _TERMINAL:
        payload["hint"] = (
            "no queue configured; continue with `hydramind worker once` or "
            f"`hydramind worker goal-once` --session-id {applied.session_id}"
        )
    print(json.dumps(payload))
    return 0


__all__ = [
    "DecisionSubmission",
    "list_stops",
    "register_decision_command",
    "run_decision",
    "submit_and_enqueue",
]
