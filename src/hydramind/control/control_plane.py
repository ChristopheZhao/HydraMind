"""ControlPlane — gate/apply loop facade.

The orchestrator submits one complete ``ExecutionEpisodeOutcome``. Control
admits its canonical snapshot before the temporary gate/apply phase.
"""

from __future__ import annotations

from typing import Any

from hydramind.control.control_decisions import (
    RuntimeDecision,
    RuntimeDecisionKind,
)
from hydramind.control.control_reports import (
    GateFn,
    evaluate_gate_result,
    evaluate_session_transition_gate,
)
from hydramind.control.episode_admission import EpisodeAdmissionStatus
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeOutcome,
    ExecutionEpisodeResult,
    SessionTransitionProposal,
)
from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.gate_contracts import NodeGatePolicy
from hydramind.control.gate_routes import gate_route
from hydramind.control.interaction_state import (
    CoordinationDecision,
    DurableInteraction,
    DurableInteractionKind,
    DurableTurn,
)
from hydramind.control.interaction_turn_lease import RecoveredDurableTurn
from hydramind.control.models import (
    EffectiveExecutionProfile,
    EffectRequest,
    EffectRequestScope,
    GoalWorkflowProposal,
    HumanDecision,
    InteractionLogRecord,
    NodeAttempt,
    OrchestratorDecision,
    RuntimeSession,
    WorkflowRevision,
)
from hydramind.control.session_decisions import undecided_stops
from hydramind.control.session_service import SessionService
from hydramind.control.states import (
    ExecutionLeaseMode,
    NodeStatus,
    SessionOrchestration,
    SessionStatus,
)
from hydramind.control.store import SessionStoreConflictError
from hydramind.mas.protocol_outcomes import CoordinatorOutcome

__all__ = [
    "ControlPlane",
    "GateFn",
    "RuntimeDecision",
    "RuntimeDecisionKind",
]


def _session_with_child_gate_policy(
    session: RuntimeSession,
    *,
    node_key: str,
    policy: NodeGatePolicy,
) -> RuntimeSession:
    """Build an evaluation-only view with the persisted child-turn policy."""

    node_specs = tuple(
        spec.model_copy(update={"gate_policy": policy})
        if spec.key == node_key
        else spec
        for spec in session.workflow_blueprint.nodes
    )
    blueprint = session.workflow_blueprint.model_copy(update={"nodes": node_specs})
    return session.model_copy(update={"workflow_blueprint": blueprint})


class ControlPlane:
    """Single entry-point for orchestrator → control transitions."""

    def __init__(
        self,
        service: SessionService,
        *,
        gate_fn: GateFn | None = None,
    ) -> None:
        self._service = service
        self._gate_fn = gate_fn

    @property
    def service(self) -> SessionService:
        """The underlying SessionService. Read-only — never reach around it."""
        return self._service

    async def create_goal_session(
        self,
        proposal: GoalWorkflowProposal,
        *,
        orchestration: SessionOrchestration,
        input_payload: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        effective_execution_profile: EffectiveExecutionProfile,
    ) -> RuntimeSession:
        """Commit an admitted goal, its workflow and the initial plan fact as one unit."""

        return await self._service.create_goal_session(
            proposal,
            orchestration=orchestration,
            input_payload=input_payload,
            metadata=metadata,
            effective_execution_profile=effective_execution_profile,
        )

    async def open_node_execution(
        self,
        session_id: str,
        node_key: str,
        *,
        harness_id: str,
        lease_mode: ExecutionLeaseMode,
        trace_id: str | None = None,
        request_payload: dict[str, Any] | None = None,
        lease_owner: str | None = None,
        lease_ttl_seconds: int = 300,
    ) -> NodeAttempt:
        """Open the control-owned execution envelope before runtime work starts."""

        session = await self._service.get_session(session_id)
        require_node_execution_authority(session, node_key)
        if session.workflow_blueprint.node_spec(node_key).config.get("execution_mode") == "subagent":
            return await self._service.start_node_execution(
                session_id, node_key, harness_id=harness_id, lease_mode=lease_mode,
                trace_id=trace_id, request_payload=request_payload,
                lease_owner=lease_owner, lease_ttl_seconds=lease_ttl_seconds,
            )
        if request_payload is not None:
            raise RuntimeError("effective Agent request requires SUBAGENT mode")
        if session.status not in {SessionStatus.RUNNING, SessionStatus.RESUMING}:
            if session.status is SessionStatus.QUEUED:
                await self._service.mark_session_running(session_id)
                session = await self._service.get_session(session_id)
            else:
                raise RuntimeError(
                    f"session {session_id} status {session.status} cannot open execution"
                )
        node = session.nodes.get(node_key)
        if node is None:
            raise RuntimeError(f"unknown node {node_key} in session {session_id}")
        if node.status is NodeStatus.QUEUED:
            await self._service.start_node(session_id, node_key)
        return await self._service.start_node_execution(
            session_id,
            node_key,
            harness_id=harness_id,
            lease_mode=lease_mode,
            trace_id=trace_id,
        )

    async def record_execution_receipt(
        self, session_id: str, execution_id: str, *, request_payload: dict[str, Any],
        trace: AgentExecutionTrace, result: ExecutionEpisodeResult, lease_token: str,
    ) -> NodeAttempt:
        for receipt_round in range(3):
            session = await self._service.get_session(session_id)
            try:
                return await self._service.record_execution_receipt(
                    session_id, execution_id, request_payload=request_payload, trace=trace,
                    result=result, lease_token=lease_token, expected_session_version=session.version,
                )
            except SessionStoreConflictError:
                if receipt_round == 2:
                    raise
        raise AssertionError("bounded receipt commit exhausted without a result")

    async def list_recoverable_node_executions(self, session_id: str) -> tuple[NodeAttempt, ...]:
        return await self._service.list_recoverable_node_executions(session_id)

    async def resume_node_execution(
        self, session_id: str, execution_id: str, *, request_payload: dict[str, Any],
        owner: str, ttl_seconds: int = 300,
    ) -> NodeAttempt:
        return await self._service.resume_node_execution(
            session_id, execution_id, request_payload=request_payload, owner=owner,
            ttl_seconds=ttl_seconds,
        )

    async def get_node_execution_result(
        self, session_id: str, execution_id: str, *, require_authorized: bool = True,
    ) -> ExecutionEpisodeOutcome:
        return await self._service.get_node_execution_result(
            session_id, execution_id, require_authorized=require_authorized,
        )

    async def grant_node_execution_lease(
        self,
        session_id: str,
        node_key: str,
        execution_id: str,
        *,
        owner: str,
        ttl_seconds: int = 300,
    ) -> NodeAttempt:
        """Grant worker/runtime ownership for one control-owned execution."""

        return await self._service.grant_execution_lease(
            session_id,
            node_key,
            execution_id,
            owner=owner,
            ttl_seconds=ttl_seconds,
        )

    async def heartbeat_node_execution_lease(
        self,
        session_id: str,
        execution_id: str,
        *,
        lease_token: str,
        ttl_seconds: int = 300,
    ) -> NodeAttempt:
        """Refresh worker/runtime ownership for one control-owned execution."""

        return await self._service.heartbeat_execution_lease(
            session_id,
            execution_id,
            lease_token=lease_token,
            ttl_seconds=ttl_seconds,
        )

    async def recover_expired_node_executions(
        self,
        session_id: str,
        *,
        actor: str | None = None,
    ) -> tuple[NodeAttempt, ...]:
        """Recover expired leased executions before orchestration scheduling."""

        return await self._service.recover_expired_node_executions(
            session_id,
            actor=actor,
        )

    async def abort_node_execution(
        self,
        session_id: str,
        execution_id: str,
        *,
        lease_token: str | None,
        reason: str,
    ) -> NodeAttempt | None:
        """Abort an execution whose episode raised; the error is not a result (ADR-0015 D6)."""

        return await self._service.abort_node_execution(
            session_id,
            execution_id,
            lease_token=lease_token,
            reason=reason,
        )

    async def prepare_effect_request(
        self,
        session_id: str,
        execution_id: str,
        *,
        tool_call_id: str,
        tool_name: str,
        round_no: int,
        arguments: dict[str, Any],
        effect_scope: EffectRequestScope,
        trace_id: str | None = None,
        request_id: str | None = None,
        lease_token: str | None = None,
    ) -> EffectRequest:
        """Allocate a Control request id or validate explicit redelivery."""

        return await self._service.prepare_effect_request(
            session_id,
            execution_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            round_no=round_no,
            arguments=arguments,
            effect_scope=effect_scope,
            trace_id=trace_id,
            request_id=request_id,
            lease_token=lease_token,
        )

    async def mark_effect_request_dispatched(
        self,
        session_id: str,
        request_id: str,
        *,
        execution_id: str,
        tool_call_id: str,
        intent_digest: str,
        metadata: dict[str, Any] | None = None,
        lease_token: str | None = None,
    ) -> EffectRequest:
        """Persist DISPATCHED and the ToolExecution link before a handler runs."""

        return await self._service.mark_effect_request_dispatched(
            session_id,
            request_id,
            execution_id=execution_id,
            tool_call_id=tool_call_id,
            intent_digest=intent_digest,
            metadata=metadata,
            lease_token=lease_token,
        )

    async def complete_effect_request(
        self,
        session_id: str,
        request_id: str,
        *,
        execution_id: str,
        tool_call_id: str,
        intent_digest: str,
        is_error: bool,
        result_content: str,
        result_preview: dict[str, Any] | None = None,
        content_length: int | None = None,
        error: str | None = None,
    ) -> EffectRequest:
        """Persist terminal request state through the single writer."""

        return await self._service.complete_effect_request(
            session_id,
            request_id,
            execution_id=execution_id,
            tool_call_id=tool_call_id,
            intent_digest=intent_digest,
            is_error=is_error,
            result_content=result_content,
            result_preview=result_preview,
            content_length=content_length,
            error=error,
        )

    async def get_effect_request(
        self,
        session_id: str,
        request_id: str,
    ) -> EffectRequest:
        return await self._service.get_effect_request(session_id, request_id)

    async def record_interaction_event(
        self,
        record: InteractionLogRecord,
    ) -> InteractionLogRecord:
        """Record one native MAS interaction event through the control layer."""

        return await self._service.record_interaction_event(
            record.session_id,
            record,
        )

    # ---- durable interaction state (authoritative, control-owned, S5a) -----

    async def start_interaction(
        self,
        session_id: str,
        *,
        interaction_id: str,
        node_key: str,
        execution_id: str,
        interaction_kind: DurableInteractionKind = "team",
        team_id: str | None,
        protocol_mode: str | None,
        topology: str | None,
        member_ids: tuple[str, ...] = (),
        workspace_id: str | None = None,
    ) -> DurableInteraction:
        """Create the authoritative durable interaction aggregate (S5a)."""

        return await self._service.start_interaction(
            session_id,
            interaction_id=interaction_id,
            node_key=node_key,
            execution_id=execution_id,
            interaction_kind=interaction_kind,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
        )

    async def admit_child_execution(
        self,
        session_id: str,
        *,
        interaction_id: str,
        node_key: str,
        execution_id: str,
        interaction_kind: DurableInteractionKind,
        turn_index: int,
        actor_id: str,
        request_payload: dict[str, Any],
        harness_id: str,
        trace_id: str,
        lease_owner: str,
        lease_ttl_seconds: int = 120,
        lease_token: str | None = None,
        team_id: str | None = None,
        protocol_mode: str | None = None,
        topology: str | None = None,
        member_ids: tuple[str, ...] = (),
        workspace_id: str | None = None,
    ) -> DurableInteraction:
        """Persist one child occurrence and claim before spawn/model/tool effects."""

        return await self._service.admit_child_execution(
            session_id,
            interaction_id=interaction_id,
            node_key=node_key,
            execution_id=execution_id,
            interaction_kind=interaction_kind,
            turn_index=turn_index,
            actor_id=actor_id,
            request_payload=request_payload,
            harness_id=harness_id,
            trace_id=trace_id,
            lease_owner=lease_owner,
            lease_ttl_seconds=lease_ttl_seconds,
            lease_token=lease_token,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
        )

    async def commit_interaction_result(
        self,
        session_id: str,
        *,
        interaction_id: str,
        execution_id: str,
        coordinator: CoordinatorOutcome | None = None,
    ) -> DurableInteraction:
        """Atomically complete a team from fully gated child facts."""

        return await self._service.commit_interaction_result(
            session_id,
            interaction_id=interaction_id,
            execution_id=execution_id,
            coordinator=coordinator,
        )

    async def fail_interaction(
        self,
        session_id: str,
        *,
        interaction_id: str,
        error: str,
    ) -> DurableInteraction:
        """Mark the durable interaction FAILED with an error (S5a)."""

        return await self._service.fail_interaction(
            session_id,
            interaction_id=interaction_id,
            error=error,
        )

    async def get_durable_interaction(
        self, session_id: str, interaction_id: str
    ) -> DurableInteraction | None:
        """Read the authoritative durable interaction aggregate (S5a)."""

        return await self._service.get_durable_interaction(
            session_id, interaction_id
        )

    async def find_resumable_interaction(
        self, session_id: str, node_key: str, *, execution_id: str
    ) -> DurableInteraction | None:
        """Find an in-progress durable interaction for ``(session, node)`` (S5b)."""

        return await self._service.find_resumable_interaction(
            session_id, node_key, execution_id=execution_id,
        )

    async def mark_interaction_resumed(
        self,
        session_id: str,
        *,
        interaction_id: str,
        recovered_from_turn_index: int,
    ) -> DurableInteraction:
        """Stamp the recovery marker when resuming from durable state (S5b)."""

        return await self._service.mark_interaction_resumed(
            session_id,
            interaction_id=interaction_id,
            recovered_from_turn_index=recovered_from_turn_index,
        )

    # ---- durable turn lease (control-owned, S5b) --------------------------

    async def grant_turn_lease(
        self,
        session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        agent_id: str,
        owner: str,
        ttl_seconds: int = 120,
        lease_token: str | None = None,
    ) -> DurableInteraction:
        """Grant a worker ownership of one durable interaction turn (S5b)."""

        return await self._service.grant_turn_lease(
            session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            agent_id=agent_id,
            owner=owner,
            ttl_seconds=ttl_seconds,
            lease_token=lease_token,
        )

    async def heartbeat_turn_lease(
        self,
        session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        lease_token: str,
        ttl_seconds: int = 120,
    ) -> DurableInteraction:
        """Refresh a worker's turn lease while it runs the turn (S5b)."""

        return await self._service.heartbeat_turn_lease(
            session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            lease_token=lease_token,
            ttl_seconds=ttl_seconds,
        )

    async def recover_expired_turn_leases(
        self,
        session_id: str,
    ) -> tuple[RecoveredDurableTurn, ...]:
        """Recover expired turn leases and mark interactions resumable (S5b)."""

        return await self._service.recover_expired_turn_leases(session_id)

    async def reserve_decision_round(self, session_id: str) -> RuntimeSession:
        """Reserve one durable orchestrator decision round before invocation.

        The returned session is FAILED when the admitted budget was exhausted.
        """

        return await self._service.reserve_decision_round(session_id)

    async def consume_orchestrator_decision(
        self,
        session_id: str,
        decision: OrchestratorDecision,
    ) -> RuntimeDecision:
        """Gate a proposed completion and commit the decision with its fact."""

        session = await self._service.get_session(session_id)
        completion_gate_result = (
            evaluate_session_transition_gate(decision.complete)
            if decision.complete is not None
            else None
        )
        committed = await self._service.commit_orchestrator_decision(
            session_id,
            decision,
            completion_gate_result=completion_gate_result,
            expected_session_version=session.version,
        )
        if committed.status is SessionStatus.COMPLETED:
            kind = RuntimeDecisionKind.COMPLETE
        elif committed.status is SessionStatus.FAILED:
            kind = RuntimeDecisionKind.FAIL
        else:
            kind = RuntimeDecisionKind.CONTINUE
        fact = next(reversed(committed.decisions))
        node = committed.nodes.get(fact.node_key) if fact.node_key else None
        return RuntimeDecision(
            kind=kind,
            session_id=session_id,
            node_key=node.key if node is not None else "",
            node_status=(
                node.status
                if node is not None
                else NodeStatus.COMPLETED
                if kind is RuntimeDecisionKind.COMPLETE
                else NodeStatus.QUEUED
            ),
            error=committed.error_message,
            session_status=committed.status,
            decision_id=fact.id,
        )

    async def consume_execution_outcome(
        self,
        session_id: str,
        outcome: ExecutionEpisodeOutcome,
    ) -> RuntimeDecision:
        """Evaluate and atomically commit one complete execution occurrence."""

        preview = await self._service.validate_execution_outcome(
            session_id,
            outcome,
        )
        admission = preview.admission
        session = preview.session
        node = session.nodes[admission.snapshot.node_key]
        if admission.status is EpisodeAdmissionStatus.DUPLICATE:
            attempt = next((item for item in node.attempts if item.id == admission.attempt_id), None)
            if attempt is None or attempt.committed_gate_result is None:
                raise RuntimeError(
                    "execution outcome was admitted without an atomic transition commit"
                )
            gate_result = attempt.committed_gate_result
        else:
            gate_result = await evaluate_gate_result(
                self._gate_fn,
                session,
                node,
                admission.snapshot,
            )
        committed = await self._service.commit_execution_outcome(
            session_id,
            admission.snapshot,
            gate_result,
            expected_session_version=session.version,
            expected_session_snapshot=session,
        )
        if committed.session.status is SessionStatus.FAILED:
            kind = RuntimeDecisionKind.FAIL
        elif committed.node.status is NodeStatus.PENDING_GATE:
            kind = RuntimeDecisionKind.AWAIT_GATE
        else:
            kind = RuntimeDecisionKind.CONTINUE
        return RuntimeDecision(
            kind=kind,
            session_id=session_id,
            node_key=committed.node.key,
            node_status=committed.node.status,
            gate=committed.gate,
            gate_route=(
                gate_route(committed.gate.result, committed.session.orchestration)
                if committed.gate is not None
                else None
            ),
            error=committed.session.error_message,
            execution_id=committed.attempt.id,
        )

    async def consume_child_execution_outcome(
        self,
        session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        outcome: ExecutionEpisodeOutcome,
        decision: CoordinationDecision | None = None,
    ) -> DurableTurn:
        """Gate and atomically commit one admitted child Harness outcome.

        ``decision`` is the coordinator's typed coordination decision parsed by
        Orchestration from the same outcome (PLAN-20260809-001 WP2a); Control
        re-validates it and records it with the turn in one write.
        """

        preview = await self._service.validate_child_execution_outcome(
            session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            outcome=outcome,
        )
        admission = preview.admission
        session = preview.session
        interaction = session.durable_interactions[interaction_id]
        turn = interaction.turn_by_index(turn_index)
        if turn is None:
            raise RuntimeError("validated child turn disappeared")
        if admission.status is EpisodeAdmissionStatus.DUPLICATE:
            if turn.committed_gate_result is None:
                raise RuntimeError(
                    "child outcome was admitted without an atomic GateResult commit"
                )
            gate_result = turn.committed_gate_result
        else:
            gate_session = _session_with_child_gate_policy(
                session,
                node_key=admission.snapshot.node_key,
                policy=turn.gate_policy,
            )
            gate_result = await evaluate_gate_result(
                self._gate_fn,
                gate_session,
                gate_session.nodes[admission.snapshot.node_key],
                admission.snapshot,
            )
        return await self._service.commit_child_execution_outcome(
            session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            outcome=admission.snapshot,
            gate_result=gate_result,
            expected_session_version=session.version,
            decision=decision,
        )

    async def consume_session_transition_proposal(
        self,
        session_id: str,
        proposal: SessionTransitionProposal,
    ) -> RuntimeDecision:
        """Gate and atomically commit an Orchestrator-owned terminal proposal.

        Control validates the proposal against the current workflow and all
        committed node transitions before the single durable write.
        """
        preview = await self._service.validate_session_transition(
            session_id,
            proposal,
        )
        prior = preview.session.committed_session_transition
        gate_result = (
            prior.gate_result
            if prior is not None
            else evaluate_session_transition_gate(preview.proposal)
        )
        completed = await self._service.commit_session_transition(
            session_id,
            preview.proposal,
            gate_result,
            expected_session_version=preview.session.version,
        )
        node_status = (
            next(iter(completed.nodes.values())).status if completed.nodes else NodeStatus.COMPLETED
        )
        return RuntimeDecision(
            kind=RuntimeDecisionKind.COMPLETE,
            session_id=session_id,
            node_key="",
            node_status=node_status,
        )

    async def pending_stops(self, session_id: str) -> tuple[RuntimeDecision, ...]:
        """Durable stops still awaiting a decision, each with its route row."""

        session = await self._service.get_session(session_id)
        return tuple(
            RuntimeDecision(
                kind=RuntimeDecisionKind.AWAIT_GATE,
                session_id=session_id,
                node_key=node.key,
                node_status=node.status,
                gate=gate,
                gate_route=gate_route(gate.result, session.orchestration),
                execution_id=gate.execution_id,
                session_status=session.status,
            )
            for gate, node in undecided_stops(session)
        )

    async def submit_decision(self, session_id: str, decision: HumanDecision) -> RuntimeDecision:
        """Atomically apply a human decision limited by its stop's route row."""

        committed = await self._service.submit_decision(session_id, decision)
        return RuntimeDecision(
            kind=(
                RuntimeDecisionKind.FAIL
                if committed.session.status is SessionStatus.FAILED
                else RuntimeDecisionKind.CONTINUE
            ),
            session_id=session_id,
            node_key=committed.node.key,
            node_status=committed.node.status,
            gate=committed.gate,
            gate_route=committed.fact.route,
            error=committed.session.error_message,
            execution_id=committed.gate.execution_id,
            session_status=committed.session.status,
            decision_id=committed.fact.id,
            duplicate=committed.duplicate,
        )

    async def apply_workflow_revision(
        self,
        session_id: str,
        revision: WorkflowRevision,
    ) -> RuntimeSession:
        """Apply a dynamic workflow revision through the control layer."""

        return await self._service.apply_workflow_revision(session_id, revision)
