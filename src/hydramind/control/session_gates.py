"""Pure gate-record helpers used inside atomic ``SessionService`` commits."""

from __future__ import annotations

from datetime import datetime

from hydramind.control.gate_contracts import EpisodeGateSubject, GateResult
from hydramind.control.models import Gate, NodeState, RuntimeSession


class GateNotFoundError(LookupError):
    """Raised when a decision targets a gate outside the session."""


def record_gate(
    node: NodeState,
    *,
    result: GateResult,
    now: datetime,
) -> Gate:
    if (
        not isinstance(result.subject, EpisodeGateSubject)
        or result.subject.node_key != node.key
    ):
        raise ValueError("gate result node does not match durable node")
    gate = Gate(result=result)
    node.gates.append(gate)
    node.updated_at = now
    return gate


def find_gate(
    session: RuntimeSession,
    gate_id: str,
) -> tuple[Gate, NodeState]:
    for node in session.nodes.values():
        for gate in node.gates:
            if gate.id == gate_id:
                return gate, node
    raise GateNotFoundError(gate_id)


__all__ = ["GateNotFoundError", "find_gate", "record_gate"]
