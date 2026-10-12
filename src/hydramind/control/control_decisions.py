"""Runtime decision contracts for the control plane."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from hydramind.control.gate_routes import GateRoute
from hydramind.control.models import Gate
from hydramind.control.states import NodeStatus, SessionStatus


class RuntimeDecisionKind(StrEnum):
    """The kind of agent-driven outcome being RECORDED (not a decision control made).

    Per ADR-0008, control is a recorder: these values label the outcome the
    orchestrator/agent drove, which control appended to the durable record.
    (The ``RuntimeDecision`` symbol name is retained; a cosmetic rename is
    deferred to S102 — the enforcement is the architecture invariant test.)
    """

    CONTINUE = "continue"  # node advanced, no gate
    AWAIT_GATE = "await_gate"  # paused on gate; caller must apply decision
    COMPLETE = "complete"  # session recorded terminal by the orchestrator
    FAIL = "fail"  # session failed
    READY_SET_EMPTY = "ready_set_empty"  # autonomous: no ready, no in-flight node


class RuntimeDecision(BaseModel):
    """Append-only RECORD of one agent-driven outcome (a recorder's record).

    Returned by ``ControlPlane.consume_execution_outcome`` or
    ``consume_session_transition_proposal``. It does NOT represent a
    business-flow decision Control invented: it reports the result of committing
    the Harness/Orchestrator proposal through the authorization boundary.
    """

    model_config = ConfigDict(frozen=True)

    kind: RuntimeDecisionKind
    session_id: str
    node_key: str
    node_status: NodeStatus
    gate: Gate | None = None
    gate_route: GateRoute | None = None  # Control's route-table row for ``gate``
    error: str | None = None
    execution_id: str | None = None
    session_status: SessionStatus | None = None
    decision_id: str | None = None  # the decision fact this record reports
    duplicate: bool = False  # a resubmitted decision that was already applied


__all__ = ["RuntimeDecision", "RuntimeDecisionKind"]
