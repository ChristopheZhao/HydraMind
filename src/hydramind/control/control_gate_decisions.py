"""Atomic gate-decision facade for ``ControlPlane``."""

from __future__ import annotations

from hydramind.control.control_decisions import RuntimeDecision, RuntimeDecisionKind
from hydramind.control.gate_routes import gate_route
from hydramind.control.models import GateDecisionInput
from hydramind.control.session_service import SessionService
from hydramind.control.states import SessionStatus


class GateDecisionExecutor:
    """Commit a decision and its authorized transition through one store write."""

    def __init__(self, service: SessionService) -> None:
        self._service = service

    async def apply_decision(
        self,
        session_id: str,
        decision: GateDecisionInput,
    ) -> RuntimeDecision:
        committed = await self._service.commit_gate_decision(session_id, decision)
        if committed.session.status is SessionStatus.FAILED:
            kind = RuntimeDecisionKind.FAIL
        else:
            kind = RuntimeDecisionKind.CONTINUE
        return RuntimeDecision(
            kind=kind,
            session_id=session_id,
            node_key=committed.node.key,
            node_status=committed.node.status,
            gate=committed.gate,
            gate_route=gate_route(committed.gate.result, committed.session.orchestration),
            error=committed.session.error_message,
            execution_id=committed.attempt.id,
        )


__all__ = ["GateDecisionExecutor"]
