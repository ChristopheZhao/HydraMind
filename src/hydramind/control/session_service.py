"""SessionService — the only public API for mutating RuntimeSession.

See ``docs/architecture/20-control-plane.md`` §3.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import hydramind.control.effect_requests as effect_request_bookkeeping
import hydramind.control.interaction_turn_lease as turn_lease_bookkeeping
import hydramind.control.session_decisions as decision_bookkeeping
import hydramind.control.session_durable_interactions as durable_interaction_bookkeeping
import hydramind.control.session_execution as execution_bookkeeping
import hydramind.control.session_gates as gate_bookkeeping
import hydramind.control.session_interactions as interaction_bookkeeping
import hydramind.control.session_lifecycle as session_lifecycle
import hydramind.control.session_node_lifecycle as node_lifecycle
import hydramind.control.session_observability as session_observability
import hydramind.control.session_persistence as session_persistence
import hydramind.control.session_workflow as workflow_bookkeeping
from hydramind.control.episode_admission import (
    ChildEpisodeAdmissionResult,
    EpisodeAdmissionResult,
    EpisodeAdmissionStatus,
    validate_child_episode_outcome,
    validate_episode_outcome,
)
from hydramind.control.episode_checks import mandatory_episode_checks, node_spec_digest
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    CommittedNodeTransitionRef,
    ExecutionEpisodeOutcome,
    ExecutionEpisodeResult,
    ExecutionReceipt,
    ProposedTransitionKind,
    SessionTransitionProposal,
)
from hydramind.control.execution_authority import (
    require_node_execution_authority,
    validate_workflow_execution_authority,
)
from hydramind.control.gate_contracts import (
    BUILTIN_SESSION_TRANSITION_POLICY,
    CheckStatus,
    EpisodeGateSubject,
    GateDisposition,
    GateResult,
    SessionGateSubject,
)
from hydramind.control.gate_routes import (
    DecisionRefusedError,
    GateRoute,
    gate_route,
)
from hydramind.control.interaction_state import (
    CoordinationDecision,
    DurableInteraction,
    DurableInteractionKind,
    DurableTurn,
    InteractionStatus,
    TurnStatus,
    canonical_child_request_digest,
    durable_interaction_id,
)
from hydramind.control.interaction_turn_lease import (
    RecoveredDurableTurn,
)
from hydramind.control.models import (
    DecisionFact,
    EffectiveExecutionProfile,
    EffectRequest,
    EffectRequestScope,
    Gate,
    GoalWorkflowProposal,
    HumanDecision,
    IdempotencyRecord,
    InteractionLogRecord,
    NodeAttempt,
    NodeState,
    OrchestratorDecision,
    RecipeInstanceBinding,
    RuntimeSession,
    SessionTransitionCommit,
    TransitionAuthorization,
    TransitionAuthorizationScope,
    TransitionAuthorizationSource,
    WorkflowBlueprint,
    WorkflowRevision,
    new_decision_id,
)
from hydramind.control.recipe_instances import admit_recipe_revision, validate_recipe_bindings
from hydramind.control.session_execution import ExecutionLeaseError
from hydramind.control.session_gates import GateNotFoundError
from hydramind.control.states import (
    AttemptStatus,
    DecisionActorKind,
    ExecutionLeaseMode,
    NodeResolution,
    NodeStatus,
    SessionOrchestration,
    SessionStatus,
    is_valid_attempt_transition,
    is_valid_node_transition,
)
from hydramind.control.store import SessionStore, SessionStoreConflictError
from hydramind.control.workflow_contract import (
    CONTROL_OWNED_PLAN_METADATA_KEYS,
    GoalWorkflowAdmission,
    WorkflowAdmissionError,
    declared_result_nodes,
    validate_workflow_blueprint,
    workflow_blueprint_digest,
)
from hydramind.mas.protocol_outcomes import CoordinatorOutcome
from hydramind.observability.emitter import Emitter


class InvalidTransitionError(RuntimeError):
    """Raised when a caller requests a state transition not on the matrix."""


class SessionNotFoundError(LookupError):
    """Raised when an operation targets an unknown session id."""


class NodeNotFoundError(LookupError):
    """Raised when an operation targets an unknown node within a session."""


@dataclass(frozen=True)
class NodeCommitResult:
    """Deep-isolated durable result of one atomic node transition commit."""

    session: RuntimeSession
    node: NodeState
    attempt: NodeAttempt
    gate: Gate | None
    duplicate: bool


@dataclass(frozen=True)
class ExecutionOutcomePreview:
    """One validated occurrence bound to the exact session snapshot gated."""

    admission: EpisodeAdmissionResult
    session: RuntimeSession


@dataclass(frozen=True)
class ChildExecutionOutcomePreview:
    """Validated child occurrence bound to the exact session snapshot gated."""

    admission: ChildEpisodeAdmissionResult
    session: RuntimeSession


@dataclass(frozen=True)
class DecisionCommitResult:
    """Deep-isolated durable result of one atomic human-decision commit."""

    session: RuntimeSession
    node: NodeState
    gate: Gate
    fact: DecisionFact
    duplicate: bool


@dataclass(frozen=True)
class SessionTransitionPreview:
    """Validated session proposal bound to the exact snapshot gated."""

    proposal: SessionTransitionProposal
    session: RuntimeSession


def _now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "DecisionCommitResult",
    "DecisionRefusedError",
    "ExecutionLeaseError",
    "ExecutionOutcomePreview",
    "GateNotFoundError",
    "InvalidTransitionError",
    "NodeCommitResult",
    "NodeNotFoundError",
    "SessionNotFoundError",
    "SessionService",
    "SessionTransitionPreview",
]


class SessionService:
    """Public CRUD + state-transition surface over a SessionStore.

    P0 assumes single-writer per session id; the framework caller is responsible
    for that guarantee. Distributed-worker lease tokens are P1.
    """

    def __init__(
        self,
        store: SessionStore,
        *,
        emitter: Emitter | None = None,
        goal_workflow_admission: GoalWorkflowAdmission | None = None,
    ) -> None:
        self._sessions = session_persistence.SessionRepository(store)
        self._events = session_observability.SessionEventReporter(emitter)
        self._goal_workflow_admission = goal_workflow_admission

    # ---- lifecycle ---------------------------------------------------------

    async def create_session(
        self,
        blueprint: WorkflowBlueprint,
        *,
        orchestration: SessionOrchestration,
        input_payload: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        effective_execution_profile: EffectiveExecutionProfile | None = None,
    ) -> RuntimeSession:
        self._reject_reserved_metadata(metadata or {}, operation="session create")
        decision_bookkeeping.admit_orchestration_mode(
            orchestration,
            expected=SessionOrchestration.DECLARED,
            profile=effective_execution_profile,
        )
        return await self._create_session(
            blueprint,
            orchestration=orchestration,
            input_payload=input_payload,
            metadata=metadata,
            effective_execution_profile=effective_execution_profile,
        )

    async def create_goal_session(
        self,
        proposal: GoalWorkflowProposal,
        *,
        orchestration: SessionOrchestration,
        input_payload: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        effective_execution_profile: EffectiveExecutionProfile,
    ) -> RuntimeSession:
        """Atomically persist a goal, its admitted workflow and the plan fact."""

        self._reject_reserved_metadata(metadata or {}, operation="goal session create")
        decision_bookkeeping.admit_orchestration_mode(
            orchestration,
            expected=SessionOrchestration.AUTONOMOUS,
            profile=effective_execution_profile,
        )
        self._admit_goal_workflow(proposal)
        return await self._create_session(
            proposal.blueprint,
            orchestration=orchestration,
            input_payload=input_payload,
            metadata=metadata,
            effective_execution_profile=effective_execution_profile,
            goal=proposal.goal,
            goal_plan_annotations=proposal.plan_annotations,
            recipe_instances=proposal.recipe_instances,
            initial_plan=proposal,
        )

    async def _create_session(
        self,
        blueprint: WorkflowBlueprint,
        *,
        orchestration: SessionOrchestration,
        input_payload: dict[str, Any] | None,
        metadata: dict[str, Any] | None,
        effective_execution_profile: EffectiveExecutionProfile | None = None,
        goal: dict[str, Any] | None = None,
        goal_plan_annotations: dict[str, Any] | None = None,
        initial_plan: GoalWorkflowProposal | None = None,
        recipe_instances: tuple[RecipeInstanceBinding, ...] = (),
    ) -> RuntimeSession:
        validate_workflow_blueprint(blueprint)
        validate_workflow_execution_authority(blueprint, orchestration)
        validate_recipe_bindings(blueprint, recipe_instances)
        initial_decision_id = new_decision_id() if initial_plan is not None else None
        session = session_lifecycle.create_runtime_session(
            blueprint,
            orchestration=orchestration,
            assignment_id=initial_decision_id or f"assignment-{uuid.uuid4().hex}",
            input_payload=input_payload or {},
            metadata=metadata or {},
            effective_execution_profile=effective_execution_profile,
            goal=goal,
            goal_plan_annotations=goal_plan_annotations,
            recipe_instances=recipe_instances,
        )
        if initial_plan is not None:
            assert initial_decision_id is not None
            decision_bookkeeping.record_initial_plan(
                session, initial_plan, now=_now(), decision_id=initial_decision_id,
            )
        await self._sessions.put(session)
        await self._events.session_created(
            session.id,
            workflow_name=blueprint.name,
            node_count=len(session.nodes),
        )
        return session

    async def get_session(self, session_id: str) -> RuntimeSession:
        return await self._sessions.get_required(
            session_id,
            missing=SessionNotFoundError,
        )

    async def mark_session_running(self, session_id: str) -> RuntimeSession:
        return await self._session_transition(session_id, SessionStatus.RUNNING)

    async def mark_session_waiting_gate(self, session_id: str) -> RuntimeSession:
        return await self._session_transition(session_id, SessionStatus.WAITING_GATE)

    async def mark_session_resuming(self, session_id: str) -> RuntimeSession:
        return await self._session_transition(session_id, SessionStatus.RESUMING)

    async def cancel_session(self, session_id: str) -> RuntimeSession:
        return await self._session_transition(session_id, SessionStatus.CANCELLED)

    async def update_session_metadata(
        self,
        session_id: str,
        metadata: dict[str, Any],
        *,
        merge: bool = True,
    ) -> RuntimeSession:
        session = await self.get_session(session_id)
        reserved = sorted(CONTROL_OWNED_PLAN_METADATA_KEYS.intersection(metadata))
        if reserved:
            raise ValueError(
                f"session metadata update cannot mutate reserved field(s): {reserved}"
            )
        if not merge and CONTROL_OWNED_PLAN_METADATA_KEYS.intersection(
            session.metadata
        ):
            raise ValueError(
                "session metadata replacement cannot remove reserved plan projection"
            )
        session_lifecycle.update_session_metadata(
            session,
            metadata,
            merge=merge,
            now=_now(),
        )
        await self._sessions.put(session)
        return session

    async def apply_workflow_revision(
        self,
        session_id: str,
        revision: WorkflowRevision,
    ) -> RuntimeSession:
        """Apply a workflow graph revision while preserving node history."""

        session = await self.get_session(session_id)
        if (
            session.goal is not None
            or session.orchestration is not SessionOrchestration.DECLARED
        ):
            raise ValueError(
                "autonomous workflow changes only through an orchestrator decision"
            )
        self._reject_reserved_metadata(
            revision.metadata,
            operation="workflow revision",
        )
        self._validate_revision_base(session, revision.expected_base_digest)
        validate_workflow_blueprint(revision.revised_blueprint)
        validate_workflow_execution_authority(revision.revised_blueprint, session.orchestration)
        return await self._commit_workflow_revision(session, revision)

    @staticmethod
    def _validate_revision_base(
        session: RuntimeSession,
        expected_base_digest: str,
    ) -> None:
        current_digest = workflow_blueprint_digest(session.workflow_blueprint)
        if current_digest != session.workflow_digest:
            raise ValueError("authoritative workflow digest does not match stored blueprint")
        if expected_base_digest != session.workflow_digest:
            raise ValueError(
                "workflow revision base is stale or does not match authoritative state"
            )

    async def _commit_workflow_revision(
        self,
        session: RuntimeSession,
        revision: WorkflowRevision,
    ) -> RuntimeSession:
        analysis = workflow_bookkeeping.analyze_workflow_revision(
            session.workflow_blueprint, revision.revised_blueprint,
        )
        affected = {*analysis.requeued_node_keys, *analysis.removed_node_keys, *analysis.added_node_keys}
        if session.orchestration is SessionOrchestration.DECLARED:
            for key in sorted(affected):
                node = session.nodes.get(key)
                attempt = None if node is None else node.latest_attempt()
                if (node is None or node.status is not NodeStatus.RUNNING or attempt is None
                        or attempt.status is not AttemptStatus.RUNNING
                        or (attempt.episode_receipt is None and attempt.episode_receipt_digest is None)):
                    continue
                execution_bookkeeping.validated_execution_receipt(session, attempt, require_current=True)
                if (attempt.admitted_outcome is not None or attempt.committed_gate_result is not None
                        or attempt.transition_authorizations
                        or execution_bookkeeping.is_execution_lease_live(attempt, as_of=_now())):
                    raise InvalidTransitionError("active running execution cannot be superseded by workflow revision")
                node_lifecycle.abort_and_requeue_node(
                    node, reason="declared workflow revision superseded the unfinalized execution",
                    now=_now(), transition_attempt=self._attempt_transition,
                    transition_node=self._node_transition,
                )
        summary = self._apply_workflow_revision(session, revision, analysis=analysis)
        self._renew_assignments(
            session, {*summary.added_node_keys, *summary.requeued_node_keys},
            f"assignment-{uuid.uuid4().hex}",
        )
        await self._sessions.put(session)
        return session

    def _apply_workflow_revision(
        self,
        session: RuntimeSession,
        revision: WorkflowRevision,
        *,
        goal_plan_annotations: dict[str, Any] | None = None,
        analysis: workflow_bookkeeping.WorkflowRevisionSummary | None = None,
    ) -> workflow_bookkeeping.WorkflowRevisionSummary:
        self._validate_revision_base(session, revision.expected_base_digest)
        summary = workflow_bookkeeping.apply_workflow_revision(
            session,
            revision,
            now=_now(),
            transition_node=self._node_transition,
            invalid_transition=self._raise_invalid_transition,
            analysis=analysis,
        )
        session.workflow_blueprint = revision.revised_blueprint
        session.workflow_digest = workflow_blueprint_digest(revision.revised_blueprint)
        session.workflow_name = revision.revised_blueprint.name
        session.workflow_version = revision.revised_blueprint.version
        if goal_plan_annotations is not None:
            session.goal_plan_annotations = dict(goal_plan_annotations)
        return summary

    @staticmethod
    def _renew_assignments(session: RuntimeSession, keys: set[str], source_id: str) -> None:
        admitted_keys = {node.key for node in session.workflow_blueprint.nodes}
        for key in sorted(keys & admitted_keys):
            session.nodes[key].assignment_id = source_id

    @staticmethod
    def _require_assignment(node: NodeState) -> str:
        if node.assignment_id is None:
            raise InvalidTransitionError(f"node {node.key!r} assignment binding is missing")
        return node.assignment_id

    @staticmethod
    def _reject_reserved_metadata(
        metadata: dict[str, Any],
        *,
        operation: str,
    ) -> None:
        reserved = sorted(CONTROL_OWNED_PLAN_METADATA_KEYS.intersection(metadata))
        if reserved:
            raise ValueError(
                f"{operation} cannot set reserved field(s): {reserved}"
            )

    def _admit_goal_workflow(self, proposal: GoalWorkflowProposal) -> None:
        admission = self._goal_workflow_admission
        if admission is None:
            raise ValueError("goal workflow admission is not configured")
        admission(proposal)

    # ---- node --------------------------------------------------------------

    async def start_node(self, session_id: str, node_key: str) -> NodeState:
        session = await self.get_session(session_id)
        node = self._require_node(session, node_key)
        require_node_execution_authority(session, node_key)
        self._require_assignment(node)
        self._node_transition(node, NodeStatus.RUNNING)
        await self._sessions.put(session)
        await self._events.node_started(session_id, node_key=node_key)
        return node

    # ---- attempt -----------------------------------------------------------

    async def start_attempt(
        self, session_id: str, node_key: str, *, harness_id: str,
        lease_mode: ExecutionLeaseMode, trace_id: str | None = None,
        request_payload: dict[str, Any] | None = None,
        lease_owner: str | None = None, lease_ttl_seconds: int = 300,
    ) -> NodeAttempt:
        session = await self.get_session(session_id)
        node = self._require_node(session, node_key)
        require_node_execution_authority(session, node_key)
        assignment_id = self._require_assignment(node)
        spec = session.workflow_blueprint.node_spec(node_key)
        subagent = spec.config.get("execution_mode") == "subagent"
        if not subagent and request_payload is not None:
            raise InvalidTransitionError("effective Agent request is only admitted for SUBAGENT mode")
        if subagent:
            if (request_payload is None or not trace_id or not lease_owner
                    or lease_mode is not ExecutionLeaseMode.LEASED):
                raise InvalidTransitionError("SUBAGENT admission requires effective request and actual leased claim")
            if session.status not in {SessionStatus.QUEUED, SessionStatus.RUNNING, SessionStatus.RESUMING}:
                raise InvalidTransitionError("session cannot admit a SUBAGENT execution")
            if node.status not in {NodeStatus.QUEUED, NodeStatus.RUNNING}:
                raise InvalidTransitionError("node cannot admit a SUBAGENT execution")
            latest = node.latest_attempt()
            if latest is not None and latest.status is AttemptStatus.RUNNING:
                raise InvalidTransitionError("node already has a running execution")
            if (latest is not None and latest.assignment_id == assignment_id
                    and (latest.status is not AttemptStatus.ABORTED
                         or latest.episode_receipt is not None or latest.episode_receipt_digest is not None)):
                raise InvalidTransitionError("same assignment requires its original execution finalization")
        attempt = NodeAttempt(
            node_key=node_key, assignment_id=assignment_id,
            node_spec_digest=node_spec_digest(spec), node_spec_snapshot=spec.model_copy(deep=True),
            request_digest=(None if request_payload is None else execution_bookkeeping.execution_request_digest(request_payload)),
            harness_id=harness_id, lease_mode=lease_mode,
            attempt_no=len(node.attempts) + 1, trace_id=trace_id,
        )
        if subagent and request_payload is not None:
            previous = node.latest_attempt()
            if (previous is not None and previous.assignment_id == assignment_id
                    and previous.status is AttemptStatus.ABORTED
                    and (previous.request_digest != attempt.request_digest
                         or previous.harness_id != attempt.harness_id)):
                raise InvalidTransitionError("SUBAGENT retry cannot change its original effective request")
        node.attempts.append(attempt)
        now = _now()
        if subagent:
            assert request_payload is not None and lease_owner is not None
            execution_bookkeeping.validate_execution_request(session, attempt, request_payload)
            if session.status is SessionStatus.QUEUED:
                session_lifecycle.transition_session(session, SessionStatus.RUNNING, now=now,
                                                     invalid_transition=self._raise_invalid_transition)
            if node.status is NodeStatus.QUEUED:
                self._node_transition(node, NodeStatus.RUNNING)
            execution_bookkeeping.grant_execution_lease(
                session, node_key, attempt.id, owner=lease_owner, ttl_seconds=lease_ttl_seconds,
                lease_token=None, now=now,
            )
        node.updated_at = now
        await self._sessions.put(session)
        await self._events.attempt_started(session_id, node_key=node_key, attempt=attempt, trace_id=trace_id)
        return attempt

    async def start_node_execution(
        self, session_id: str, node_key: str, *, harness_id: str,
        lease_mode: ExecutionLeaseMode, trace_id: str | None = None,
        request_payload: dict[str, Any] | None = None,
        lease_owner: str | None = None, lease_ttl_seconds: int = 300,
    ) -> NodeAttempt:
        execution = await self.start_attempt(
            session_id, node_key, harness_id=harness_id, lease_mode=lease_mode, trace_id=trace_id,
            request_payload=request_payload, lease_owner=lease_owner, lease_ttl_seconds=lease_ttl_seconds,
        )
        await self._events.node_execution_started(session_id, node_key=node_key,
                                                  attempt=execution, trace_id=trace_id)
        return execution

    async def record_execution_receipt(
        self, session_id: str, execution_id: str, *, request_payload: dict[str, Any],
        trace: AgentExecutionTrace, result: ExecutionEpisodeResult, lease_token: str,
        expected_session_version: int,
    ) -> NodeAttempt:
        from hydramind.control.episode_admission import validate_tool_result_evidence

        session = await self.get_session(session_id)
        if session.version != expected_session_version:
            raise SessionStoreConflictError("session changed before receipt commit")
        attempt, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        execution_bookkeeping.validate_execution_request(session, attempt, request_payload)
        if attempt.node_spec_snapshot is None or attempt.node_spec_snapshot.config.get("execution_mode") != "subagent":
            raise InvalidTransitionError("only SUBAGENT records a Harness receipt")
        receipt = ExecutionReceipt(request_digest=attempt.request_digest or "", trace=trace,
                                   capture_lease_token=lease_token, result=result)
        if attempt.episode_receipt is not None or attempt.episode_receipt_digest is not None:
            original = execution_bookkeeping.validated_execution_receipt(session, attempt, require_current=True)
            if original.canonical_digest() != receipt.canonical_digest():
                raise InvalidTransitionError("execution already has a different Harness receipt")
            return attempt.model_copy(deep=True)
        if (session.status not in {SessionStatus.RUNNING, SessionStatus.RESUMING}
                or node.status is not NodeStatus.RUNNING or attempt.admitted_outcome is not None
                or trace.session_id != session.id or trace.node_key != node.key
                or trace.execution_id != attempt.id or trace.trace_id != attempt.trace_id
                or trace.assignment_id != attempt.assignment_id):
            raise InvalidTransitionError("Harness receipt source is not the current running execution")
        execution_bookkeeping.assert_node_agent_execution_claim(
            session, attempt, lease_token=lease_token,
        )
        execution_bookkeeping.validate_result_evidence(session, attempt, receipt.result)
        validate_tool_result_evidence(session, attempt, execution_id=attempt.id, node_key=node.key,
                                     trace_id=trace.trace_id, tool_evidence=receipt.result.tool_evidence)
        attempt.episode_receipt = receipt
        attempt.episode_receipt_digest = receipt.canonical_digest()
        session.updated_at = _now()
        await self._sessions.put(session)
        return attempt.model_copy(deep=True)

    async def list_recoverable_node_executions(self, session_id: str) -> tuple[NodeAttempt, ...]:
        session = await self.get_session(session_id)
        if session.status not in {SessionStatus.RUNNING, SessionStatus.RESUMING}:
            return ()
        found = []
        for node in session.nodes.values():
            attempt = node.latest_attempt()
            if (node.status is not NodeStatus.RUNNING or attempt is None
                    or attempt.status is not AttemptStatus.RUNNING or attempt.admitted_outcome is not None):
                continue
            execution_bookkeeping.validate_execution_snapshot(session, attempt, require_current=True)
            if attempt.episode_receipt is None and attempt.episode_receipt_digest is None:
                if (attempt.node_spec_snapshot is not None
                        and attempt.node_spec_snapshot.config.get("execution_mode") == "subagent"
                        and not execution_bookkeeping.has_execution_lease_metadata(attempt)):
                    raise ExecutionLeaseError("running SUBAGENT has neither a result receipt nor a claim")
                continue
            execution_bookkeeping.validated_execution_receipt(session, attempt, require_current=True)
            if not execution_bookkeeping.is_execution_lease_live(attempt, as_of=_now()):
                found.append(attempt.model_copy(deep=True))
        return tuple(found)

    async def resume_node_execution(
        self, session_id: str, execution_id: str, *, request_payload: dict[str, Any],
        owner: str, ttl_seconds: int = 300,
    ) -> NodeAttempt:
        session = await self.get_session(session_id)
        attempt, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        execution_bookkeeping.validate_execution_request(session, attempt, request_payload)
        execution_bookkeeping.validated_execution_receipt(session, attempt, require_current=True)
        if (session.status not in {SessionStatus.RUNNING, SessionStatus.RESUMING}
                or node.status is not NodeStatus.RUNNING or attempt.status is not AttemptStatus.RUNNING
                or attempt.admitted_outcome is not None or attempt.committed_gate_result is not None
                or attempt.transition_authorizations):
            raise InvalidTransitionError("execution is not available for receipt finalization")
        execution_bookkeeping.grant_execution_lease(session, node.key, attempt.id, owner=owner,
                                                   ttl_seconds=ttl_seconds, lease_token=None, now=_now())
        await self._sessions.put(session)
        return attempt.model_copy(deep=True)

    async def get_node_execution_result(
        self, session_id: str, execution_id: str, *, require_authorized: bool = True,
    ) -> ExecutionEpisodeOutcome:
        session = await self.get_session(session_id)
        return execution_bookkeeping.committed_execution_facts(
            session, execution_id, require_authorized=require_authorized,
        )

    async def recover_expired_node_executions(
        self,
        session_id: str,
        *,
        as_of: datetime | None = None,
        actor: str | None = None,
    ) -> tuple[NodeAttempt, ...]:
        """Abort expired leased node executions and make their nodes schedulable."""

        session = await self.get_session(session_id)
        now = as_of or _now()
        recovered = node_lifecycle.recover_expired_node_execution_leases(
            session,
            now=now,
            transition_attempt=self._attempt_transition,
            transition_node=self._node_transition,
        )

        if not recovered:
            return ()

        effect_request_bookkeeping.mark_dispatched_requests_unknown(
            session,
            {item.attempt.id for item in recovered},
            now=now,
        )
        session.updated_at = now
        await self._sessions.put(session)
        for recovered_execution in recovered:
            attempt = recovered_execution.attempt
            expires_at = recovered_execution.lease_expires_at
            if attempt.episode_receipt is not None:
                continue
            await self._events.expired_node_execution_aborted(
                session_id,
                node_key=recovered_execution.node_key,
                attempt=attempt,
                actor=actor,
                lease_owner=recovered_execution.lease_owner,
                lease_expires_at=(
                    expires_at.isoformat() if expires_at is not None else None
                ),
            )
            await self._events.recovered_node_revised(
                session_id,
                node_key=recovered_execution.node_key,
                attempt=attempt,
                actor=actor,
            )
        return tuple(recovered_execution.attempt for recovered_execution in recovered)

    async def abort_node_execution(
        self,
        session_id: str,
        execution_id: str,
        *,
        lease_token: str | None,
        reason: str,
    ) -> NodeAttempt | None:
        """Abort a running execution on a runtime error, as lease expiry would.

        The attempt is ABORTED, its node QUEUED, its dispatched effects UNKNOWN
        and its child-turn leases reverted for resume. No gate, decision or
        session status is written. An execution no longer running is a no-op.
        """

        session = await self.get_session(session_id)
        now = _now()
        attempt, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        if (attempt.admitted_outcome is not None or attempt.admitted_outcome_digest is not None
                or attempt.committed_gate_result is not None or attempt.transition_authorizations):
            execution_bookkeeping.committed_execution_facts(session, attempt.id, require_authorized=False)
            return None
        if attempt.status is not AttemptStatus.RUNNING:
            return None
        if attempt.lease_mode is ExecutionLeaseMode.LEASED:
            execution_bookkeeping.assert_execution_lease(
                attempt,
                lease_token or "",
                as_of=now,
                allow_expired=True,
            )
        if attempt.episode_receipt is not None or attempt.episode_receipt_digest is not None:
            execution_bookkeeping.validated_execution_receipt(session, attempt, require_current=True)
            if attempt.admitted_outcome is not None:
                return None
            execution_bookkeeping.clear_execution_lease(attempt)
            session.updated_at = now
            await self._sessions.put(session)
            return attempt.model_copy(deep=True)
        if node.latest_attempt() is not attempt:
            raise InvalidTransitionError(
                f"execution {execution_id!r} is not the latest attempt of {node.key!r}"
            )
        aborted = node_lifecycle.abort_and_requeue_node(
            node,
            reason=reason,
            now=now,
            transition_attempt=self._attempt_transition,
            transition_node=self._node_transition,
        )
        if aborted is None:
            raise InvalidTransitionError(f"execution {execution_id!r} did not abort")
        turns = turn_lease_bookkeeping.recover_execution_turn_leases(
            session,
            execution_id=execution_id,
            now=now,
        )
        turn_execution_ids = {
            turn.attempt_id
            for item in turns
            if (
                turn := session.durable_interactions[
                    item.interaction_id
                ].turn_by_index(item.turn_index)
            )
            is not None
            and turn.attempt_id is not None
        }
        effect_request_bookkeeping.mark_dispatched_requests_unknown(
            session,
            {execution_id, *turn_execution_ids},
            now=now,
        )
        session.updated_at = now
        await self._sessions.put(session)
        await self._events.node_execution_aborted(
            session_id,
            node_key=node.key,
            attempt=aborted,
            reason=reason,
        )
        await self._events.node_revised(session_id, node=node, reason=reason)
        return aborted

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
        """Allocate a new opaque request id or validate explicit redelivery."""

        session = await self.get_session(session_id)
        request = effect_request_bookkeeping.prepare_effect_request(
            session,
            execution_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            round_no=round_no,
            arguments=arguments,
            effect_scope=effect_scope,
            trace_id=trace_id,
            request_id=request_id,
            lease_token=lease_token,
            now=_now(),
        )
        if request_id is None:
            await self._sessions.put(session)
        return request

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
        """Durably authorize dispatch and link its ToolExecution projection."""

        session = await self.get_session(session_id)
        request = effect_request_bookkeeping.mark_effect_request_dispatched(
            session,
            request_id,
            execution_id=execution_id,
            tool_call_id=tool_call_id,
            intent_digest=intent_digest,
            metadata=metadata,
            lease_token=lease_token,
            now=_now(),
        )
        await self._sessions.put(session)
        return request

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
        """Persist terminal effect state and ToolExecution evidence atomically."""

        session = await self.get_session(session_id)
        request = effect_request_bookkeeping.complete_effect_request(
            session,
            request_id,
            execution_id=execution_id,
            tool_call_id=tool_call_id,
            intent_digest=intent_digest,
            is_error=is_error,
            result_content=result_content,
            result_preview=result_preview,
            content_length=content_length,
            error=error,
            now=_now(),
        )
        await self._sessions.put(session)
        return request

    async def get_effect_request(
        self,
        session_id: str,
        request_id: str,
    ) -> EffectRequest:
        """Read one request from this session without mutating durable state."""

        session = await self.get_session(session_id)
        return effect_request_bookkeeping.get_effect_request(session, request_id)

    async def record_interaction_event(
        self,
        session_id: str,
        record: InteractionLogRecord,
    ) -> InteractionLogRecord:
        """Append one native MAS interaction log record through the control layer.

        Idempotent under duplicate delivery (S4c): the record is deduped by a
        stable idempotency key derived from its logical identity
        (interaction/event-kind/turn/actor/execution). A replayed interaction
        turn finds its key already in the durable ledger and is NOT appended a
        second time, so a duplicate queue delivery cannot double-count turns.
        """

        session = await self.get_session(session_id)
        key = interaction_bookkeeping.interaction_idempotency_key(record)
        if key in session.processed_idempotency_keys:
            return record
        recorded = interaction_bookkeeping.append_interaction_log(
            session,
            record,
            now=_now(),
        )
        session.processed_idempotency_keys[key] = IdempotencyRecord(
            key=key,
            kind="interaction",
            detail={
                "interaction_id": record.interaction_id,
                "event_kind": record.event_kind.value,
            },
        )
        await self._sessions.put(session)
        return recorded

    # ---- durable interaction state (authoritative, control-owned, S5a) -----

    @staticmethod
    def _require_declared_team_interaction(session: RuntimeSession, node_key: str) -> None:
        spec = session.workflow_blueprint.node_spec(node_key)
        require_node_execution_authority(session, node_key)
        if spec.config.get("execution_mode") != "team" or spec.config.get("mas_team") is None:
            raise InvalidTransitionError("durable child execution is reserved for declared TEAM")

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
        """Create the authoritative durable interaction aggregate (S5a).

        This is the AUTHORITATIVE durable form of native MAS interaction state —
        distinct from the ``InteractionLogRecord`` preview projection. Only
        ``SessionService`` writes it (single-writer). Idempotent: a replayed
        start returns the existing aggregate without resetting it.
        """

        session = await self.get_session(session_id)
        parent, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        if (
            node.key != node_key or parent.node_key != node_key or parent.assignment_id is None
            or parent.assignment_id != self._require_assignment(node)
        ):
            raise InvalidTransitionError("interaction parent assignment binding conflicts")
        if interaction_id not in session.durable_interactions and (
            parent.status is not AttemptStatus.RUNNING
            or node.status is not NodeStatus.RUNNING
            or node.latest_attempt() is not parent
        ):
            raise InvalidTransitionError("interaction parent is not the current running execution")
        existed = interaction_id in session.durable_interactions
        if not existed:
            self._require_declared_team_interaction(session, node_key)
            if interaction_kind != "team":
                raise InvalidTransitionError("new single-agent interactions are retired")
        interaction = durable_interaction_bookkeeping.start_durable_interaction(
            session,
            interaction_id=interaction_id,
            node_key=node_key,
            execution_id=execution_id,
            interaction_kind=interaction_kind,
            team_id=team_id,
            protocol_mode=protocol_mode,
            topology=topology,
            member_ids=member_ids,
            workspace_id=workspace_id,
            now=_now(),
        )
        if not existed:
            await self._sessions.put(session)
        return interaction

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
        """Persist one child occurrence and lease before any child side effect."""

        session = await self.get_session(session_id)
        if session.status in {
            SessionStatus.COMPLETED,
            SessionStatus.FAILED,
            SessionStatus.CANCELLED,
        }:
            raise InvalidTransitionError(
                f"session {session_id!r}: cannot admit child execution "
                f"while {session.status.value}"
            )
        if node_key not in session.nodes:
            raise NodeNotFoundError(
                f"node {node_key!r} not found in session {session_id!r}"
            )
        # ADR-0013: sub-agents are leaf executors. Only the orchestrator's node
        # execution may admit a child; a child episode's own attempt id can
        # never be the requesting parent, so it cannot spawn or assign.
        if any(
            turn.attempt_id == execution_id
            for interaction in session.durable_interactions.values()
            for turn in interaction.turns
        ):
            raise InvalidTransitionError(
                "child execution admission conflict: a sub-agent episode "
                f"{execution_id!r} may not spawn or assign; only the orchestrator's "
                "node execution admits children"
            )
        try:
            parent_attempt, parent_node = execution_bookkeeping.find_attempt_by_id(
                session,
                execution_id,
            )
        except ExecutionLeaseError as exc:
            raise InvalidTransitionError(
                f"parent execution {execution_id!r} not found"
            ) from exc
        if parent_node.key != node_key:
            raise InvalidTransitionError(
                "child execution admission conflict: parent execution belongs "
                f"to node {parent_node.key!r}, not {node_key!r}"
            )
        if (
            parent_attempt.status is not AttemptStatus.RUNNING
            or parent_node.status is not NodeStatus.RUNNING
            or parent_node.latest_attempt() is not parent_attempt
        ):
            raise InvalidTransitionError(
                "child execution admission conflict: parent execution is not "
                "the current running node execution"
            )
        if parent_attempt.harness_id != harness_id:
            raise InvalidTransitionError(
                "child execution admission conflict: selected Harness differs "
                "from the parent execution"
            )
        if (
            parent_attempt.assignment_id is None
            or parent_attempt.assignment_id != self._require_assignment(parent_node)
        ):
            raise InvalidTransitionError("child parent assignment binding is missing or stale")
        existing_interaction = session.durable_interactions.get(interaction_id)
        existing_turn = None if existing_interaction is None else existing_interaction.turn_by_index(turn_index)
        if existing_turn is None or existing_turn.status is not TurnStatus.COMPLETED:
            self._require_declared_team_interaction(session, node_key)
            if interaction_kind != "team":
                raise InvalidTransitionError("new single-agent child admission is retired")
        request_digest = canonical_child_request_digest(request_payload)
        interaction, changed = (
            durable_interaction_bookkeeping.admit_durable_child_execution(
                session,
                interaction_id=interaction_id,
                node_key=node_key,
                execution_id=execution_id,
                interaction_kind=interaction_kind,
                turn_index=turn_index,
                actor_id=actor_id,
                request_digest=request_digest,
                harness_id=harness_id,
                trace_id=trace_id,
                lease_owner=lease_owner,
                lease_token=lease_token,
                lease_ttl_seconds=lease_ttl_seconds,
                team_id=team_id,
                protocol_mode=protocol_mode,
                topology=topology,
                member_ids=member_ids,
                workspace_id=workspace_id,
                now=_now(),
            )
        )
        if changed:
            await self._sessions.put(session)
        return interaction

    async def commit_interaction_result(
        self,
        session_id: str,
        *,
        interaction_id: str,
        execution_id: str,
        coordinator: CoordinatorOutcome | None = None,
    ) -> DurableInteraction:
        """Atomically complete a team from its fully gated child facts."""

        session = await self.get_session(session_id)
        interaction = session.durable_interactions.get(interaction_id)
        if interaction is None:
            raise InvalidTransitionError(
                f"durable interaction {interaction_id!r} is missing"
            )
        parent, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        if (
            interaction.id != interaction_id or interaction.session_id != session.id
            or parent.node_key != interaction.node_key
            or parent.assignment_id is None
            or interaction.assignment_id != parent.assignment_id
            or parent.assignment_id != self._require_assignment(node)
        ):
            raise InvalidTransitionError("interaction parent assignment binding conflicts")
        if interaction.status is InteractionStatus.COMPLETED:
            return durable_interaction_bookkeeping.commit_durable_interaction_result(
                session,
                interaction_id=interaction_id,
                coordinator=coordinator,
                now=_now(),
            )
        if session.status in {
            SessionStatus.COMPLETED,
            SessionStatus.FAILED,
            SessionStatus.CANCELLED,
        }:
            raise InvalidTransitionError(
                f"session {session_id!r}: cannot complete interaction "
                f"while {session.status.value}"
            )
        try:
            parent_attempt, parent_node = execution_bookkeeping.find_attempt_by_id(
                session,
                execution_id,
            )
        except ExecutionLeaseError as exc:
            raise InvalidTransitionError(
                f"interaction parent execution {execution_id!r} not found"
            ) from exc
        if (
            parent_node.key != interaction.node_key
            or parent_attempt.status is not AttemptStatus.RUNNING
            or parent_node.status is not NodeStatus.RUNNING
            or parent_node.latest_attempt() is not parent_attempt
        ):
            raise InvalidTransitionError(
                "interaction parent execution is not the current running "
                "node execution"
            )
        interaction = (
            durable_interaction_bookkeeping.commit_durable_interaction_result(
                session,
                interaction_id=interaction_id,
                coordinator=coordinator,
                now=_now(),
            )
        )
        await self._sessions.put(session)
        return interaction

    async def fail_interaction(
        self,
        session_id: str,
        *,
        interaction_id: str,
        error: str,
    ) -> DurableInteraction:
        """Persist conservative team failure through the Control single writer."""

        session = await self.get_session(session_id)
        interaction = durable_interaction_bookkeeping.fail_durable_interaction(
            session,
            interaction_id=interaction_id,
            error=error,
            now=_now(),
        )
        await self._sessions.put(session)
        return interaction

    async def get_durable_interaction(
        self, session_id: str, interaction_id: str
    ) -> DurableInteraction | None:
        """Read the authoritative durable interaction aggregate (S5a)."""

        session = await self.get_session(session_id)
        return session.durable_interactions.get(interaction_id)

    async def list_durable_interactions(
        self, session_id: str
    ) -> tuple[DurableInteraction, ...]:
        """Read all authoritative durable interaction aggregates (S5a)."""

        session = await self.get_session(session_id)
        return tuple(session.durable_interactions.values())

    async def find_resumable_interaction(
        self, session_id: str, node_key: str, *, execution_id: str
    ) -> DurableInteraction | None:
        """Find an in-progress durable interaction for ``(session, node)`` (S5b).

        The durable interaction belongs to the admitted assignment:
        ``interaction_id`` is keyed by ``(session_id, node_key, assignment_id)``
        (see ``durable_interaction_id``), so a fresh node attempt (new
        ``execution_id``, after the prior attempt's node lease expired and the
        node requeued) can locate the prior interaction and CONTINUE it. Returns
        the interaction only when it is RUNNING with at least one completed turn
        (i.e. there is recorded progress worth resuming); otherwise ``None`` so
        the caller starts fresh.
        """

        session = await self.get_session(session_id)
        parent, node = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        if (
            node.key != node_key or parent.node_key != node_key or parent.assignment_id is None
            or parent.assignment_id != self._require_assignment(node)
        ):
            raise InvalidTransitionError("resumable interaction assignment binding conflicts")
        interaction_id = durable_interaction_id(session_id, node_key, parent.assignment_id)
        interaction = session.durable_interactions.get(interaction_id)
        if interaction is None:
            return None
        if (
            interaction.id != interaction_id or interaction.session_id != session_id
            or interaction.node_key != node_key
            or interaction.assignment_id != parent.assignment_id
        ):
            raise InvalidTransitionError("stored interaction assignment binding conflicts")
        if interaction.status is not InteractionStatus.RUNNING:
            return None
        has_completed = any(
            turn.status is TurnStatus.COMPLETED for turn in interaction.turns
        )
        if not has_completed:
            return None
        return interaction

    async def mark_interaction_resumed(
        self,
        session_id: str,
        *,
        interaction_id: str,
        recovered_from_turn_index: int,
    ) -> DurableInteraction:
        """Stamp the recovery marker when resuming from durable state (S5b)."""

        session = await self.get_session(session_id)
        interaction = durable_interaction_bookkeeping.mark_durable_interaction_resumed(
            session,
            interaction_id=interaction_id,
            recovered_from_turn_index=recovered_from_turn_index,
            now=_now(),
        )
        await self._sessions.put(session)
        return interaction

    # ---- durable turn lease (control-owned, S5b) ---------------------------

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
        """Grant a worker ownership of one durable interaction turn (S5b).

        Mirrors ``grant_execution_lease`` at turn granularity: a completed turn
        or one with a live lease cannot be re-granted.
        """

        session = await self.get_session(session_id)
        existing = session.durable_interactions.get(interaction_id)
        if existing is None:
            raise InvalidTransitionError("interaction is missing")
        self._require_declared_team_interaction(session, existing.node_key)
        interaction = turn_lease_bookkeeping.grant_durable_turn_lease(
            session,
            interaction_id=interaction_id,
            turn_index=turn_index,
            agent_id=agent_id,
            owner=owner,
            ttl_seconds=ttl_seconds,
            lease_token=lease_token,
            now=_now(),
        )
        await self._sessions.put(session)
        return interaction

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

        session = await self.get_session(session_id)
        interaction = turn_lease_bookkeeping.heartbeat_durable_turn_lease(
            session,
            interaction_id=interaction_id,
            turn_index=turn_index,
            lease_token=lease_token,
            ttl_seconds=ttl_seconds,
            now=_now(),
        )
        await self._sessions.put(session)
        return interaction

    async def recover_expired_turn_leases(
        self,
        session_id: str,
        *,
        as_of: datetime | None = None,
    ) -> tuple[RecoveredDurableTurn, ...]:
        """Recover expired turn leases and mark interactions resumable (S5b).

        Mirrors ``recover_expired_node_executions``: an expired turn lease (a
        crashed worker) is reverted to PENDING and its interaction's
        ``recovered_from_turn_index`` is set to the lowest not-yet-completed turn
        index. A still-live lease is left untouched.
        """

        session = await self.get_session(session_id)
        now = as_of or _now()
        recovered = turn_lease_bookkeeping.recover_expired_durable_turn_leases(
            session,
            now=now,
        )
        if not recovered:
            return ()
        recovered_execution_ids = {
            turn.attempt_id
            for item in recovered
            if (
                turn := session.durable_interactions[
                    item.interaction_id
                ].turn_by_index(item.turn_index)
            )
            is not None
            and turn.attempt_id is not None
        }
        effect_request_bookkeeping.mark_dispatched_requests_unknown(
            session,
            recovered_execution_ids,
            now=now,
        )
        session.updated_at = now
        await self._sessions.put(session)
        return recovered

    # ---- execution lease ---------------------------------------------------

    async def grant_execution_lease(
        self,
        session_id: str,
        node_key: str,
        execution_id: str,
        *,
        owner: str,
        ttl_seconds: int = 300,
        lease_token: str | None = None,
    ) -> NodeAttempt:
        session = await self.get_session(session_id)
        now = _now()
        existing, _ = execution_bookkeeping.find_attempt_by_id(session, execution_id)
        if existing.episode_receipt is not None or existing.episode_receipt_digest is not None:
            raise ExecutionLeaseError("receipt finalization requires request-bound resume admission")
        attempt = execution_bookkeeping.grant_execution_lease(
            session,
            node_key,
            execution_id,
            owner=owner,
            ttl_seconds=ttl_seconds,
            lease_token=lease_token,
            now=now,
        )
        await self._sessions.put(session)
        expires_at = attempt.lease_expires_at
        if expires_at is None:
            raise ExecutionLeaseError("execution lease expiry was not set")
        await self._events.execution_lease_granted(
            session_id,
            attempt=attempt,
            lease_expires_at=expires_at.isoformat(),
        )
        return attempt

    async def assert_execution_lease(
        self,
        session_id: str,
        execution_id: str,
        lease_token: str,
        *,
        allow_expired: bool = False,
    ) -> NodeAttempt:
        session = await self.get_session(session_id)
        attempt, _node = execution_bookkeeping.find_attempt_by_id(
            session, execution_id
        )
        execution_bookkeeping.assert_execution_lease(
            attempt,
            lease_token,
            as_of=_now(),
            allow_expired=allow_expired,
        )
        return attempt

    async def heartbeat_execution_lease(
        self,
        session_id: str,
        execution_id: str,
        *,
        lease_token: str,
        ttl_seconds: int = 300,
    ) -> NodeAttempt:
        session = await self.get_session(session_id)
        now = _now()
        attempt = execution_bookkeeping.heartbeat_execution_lease(
            session,
            execution_id,
            lease_token=lease_token,
            ttl_seconds=ttl_seconds,
            now=now,
        )
        await self._sessions.put(session)
        expires_at = attempt.lease_expires_at
        if expires_at is None:
            raise ExecutionLeaseError("execution lease expiry was not set")
        await self._events.execution_lease_heartbeat(
            session_id,
            attempt=attempt,
            lease_expires_at=expires_at.isoformat(),
        )
        return attempt

    async def release_execution_lease(
        self,
        session_id: str,
        execution_id: str,
        *,
        lease_token: str,
    ) -> NodeAttempt:
        session = await self.get_session(session_id)
        attempt, owner = execution_bookkeeping.release_execution_lease(
            session,
            execution_id,
            lease_token=lease_token,
            now=_now(),
        )
        await self._sessions.put(session)
        await self._events.execution_lease_released(
            session_id,
            attempt=attempt,
            owner=owner,
        )
        return attempt

    # ---- decisions on gate stops (ADR-0015 D3) -----------------------------

    async def submit_decision(
        self,
        session_id: str,
        decision: HumanDecision,
    ) -> DecisionCommitResult:
        """Apply one human decision, its fact and its authorization in one put.

        The stop's route row limits the allowed dispositions; a refusal raises
        ``DecisionRefusedError`` before the put. Resubmitting the same decision
        id with the same content is a duplicate; with other content, a refusal.
        """

        session = await self.get_session(session_id)
        existing = next(
            (fact for fact in session.decisions if fact.id == decision.decision_id),
            None,
        )
        if existing is not None:
            if (
                existing.actor_kind is not DecisionActorKind.HUMAN
                or existing.delta_digest != decision.content_digest
                or existing.gate_id is None
            ):
                raise DecisionRefusedError(
                    f"decision {decision.decision_id!r} was already submitted "
                    "with different content"
                )
            gate, node = decision_bookkeeping.stop_for_decision(session, existing.gate_id)
            return DecisionCommitResult(
                session=session.model_copy(deep=True),
                node=node.model_copy(deep=True),
                gate=gate.model_copy(deep=True),
                fact=existing,
                duplicate=True,
            )
        gate, node = decision_bookkeeping.stop_for_decision(session, decision.gate_id)
        decision_bookkeeping.admit_resolution(
            session,
            gate,
            actor_kind=DecisionActorKind.HUMAN,
            resolution=decision.resolution,
            accepted_checks=decision.accepted_checks,
        )
        attempt = self._stopped_attempt(node, gate)
        now = _now()
        base_workflow_digest = session.workflow_digest
        reason = self._apply_resolution(
            session,
            node,
            attempt,
            gate,
            resolution=decision.resolution,
            decision_id=decision.decision_id,
            now=now,
        )
        if decision.resolution in {NodeResolution.REDO, NodeResolution.REPLACE}:
            self._renew_assignments(session, {node.key}, decision.decision_id)
        fact = decision_bookkeeping.record_human_fact(
            session,
            decision,
            gate=gate,
            base_workflow_digest=base_workflow_digest,
            now=now,
        )
        self._require_decision_fact(session, attempt)
        session.updated_at = now
        await self._sessions.put(session)
        await self._emit_decision_commit(
            session, node, attempt, gate, fact, reason=reason
        )
        return DecisionCommitResult(
            session=session.model_copy(deep=True),
            node=node.model_copy(deep=True),
            gate=gate.model_copy(deep=True),
            fact=fact,
            duplicate=False,
        )

    def _apply_resolution(
        self,
        session: RuntimeSession,
        node: NodeState,
        attempt: NodeAttempt,
        gate: Gate,
        *,
        resolution: NodeResolution,
        decision_id: str,
        now: datetime,
    ) -> str:
        """Apply one admitted resolution in memory; the caller records its fact and puts."""

        self._validate_decision_target(attempt, gate)
        attempt.transition_authorizations.append(
            self._authorization_from_decision(session, attempt, gate, decision_id)
        )
        reason = f"gate {gate.name} resolved {resolution.value}"
        if resolution is NodeResolution.ACCEPT:
            self._execute_accepted_proposal(session, node, gate, now=now)
        elif resolution in {NodeResolution.REDO, NodeResolution.REPLACE}:
            self._node_transition(node, NodeStatus.NEEDS_REVISION)
            aborted = node_lifecycle.abort_and_requeue_node(
                node,
                reason=reason,
                now=now,
                transition_attempt=self._attempt_transition,
                transition_node=self._node_transition,
            )
            if aborted is None:
                raise InvalidTransitionError("redo has no running execution")
            self._resume_waiting_session(session, now=now)
        else:
            subject = gate.result.subject
            error = (
                subject.proposal.reason
                if gate.execution_failed
                and isinstance(subject, EpisodeGateSubject)
                and subject.proposal.reason
                else f"gate {gate.name} rejected"
            )
            self._commit_failed_execution(session, node, error=error, now=now)
        node.updated_at = now
        return reason

    def _execute_accepted_proposal(
        self,
        session: RuntimeSession,
        node: NodeState,
        gate: Gate,
        *,
        now: datetime,
    ) -> None:
        """An accept executes the gated original proposal (ADR-0015 D2)."""

        subject = gate.result.subject
        if not isinstance(subject, EpisodeGateSubject):
            raise InvalidTransitionError("node gate decision requires an episode GateResult")
        proposal = subject.proposal
        if proposal.kind is ProposedTransitionKind.COMPLETE:
            self._node_transition(node, NodeStatus.APPROVED)
            self._node_transition(node, NodeStatus.COMPLETED)
            completed = node_lifecycle.complete_running_attempt(
                node,
                output=None,
                now=now,
                transition_attempt=self._attempt_transition,
            )
            if completed is None:
                raise InvalidTransitionError("accepted proposal has no running execution")
            self._resume_waiting_session(session, now=now)
        elif proposal.kind is ProposedTransitionKind.FAIL:
            self._commit_failed_execution(
                session, node, error=proposal.reason or "accepted failure proposal", now=now
            )
        else:
            self._node_transition(node, NodeStatus.NEEDS_REVISION)
            aborted = node_lifecycle.abort_and_requeue_node(
                node,
                reason=proposal.reason or "accepted requeue proposal",
                now=now,
                transition_attempt=self._attempt_transition,
                transition_node=self._node_transition,
            )
            if aborted is None:
                raise InvalidTransitionError("accepted requeue proposal has no running execution")
            self._resume_waiting_session(session, now=now)

    @staticmethod
    def _stopped_attempt(node: NodeState, gate: Gate) -> NodeAttempt:
        attempt = node.latest_attempt()
        if attempt is None or attempt.id != gate.execution_id:
            raise InvalidTransitionError("pending gate has no node execution")
        return attempt

    @staticmethod
    def _require_decision_fact(session: RuntimeSession, attempt: NodeAttempt) -> None:
        """A DECISION authorization must resolve to its fact in this session."""

        authorization = attempt.transition_authorizations[-1]
        fact = next(
            (item for item in session.decisions if item.id == authorization.decision_id),
            None,
        )
        if (
            authorization.source is not TransitionAuthorizationSource.DECISION
            or fact is None
            or fact.gate_id != authorization.gate_result_id
            or fact.proposal_digest != authorization.proposal_digest
            or fact.node_key != authorization.node_key
        ):
            raise InvalidTransitionError(
                "decision authorization does not resolve to its decision fact"
            )

    # ---- orchestrator decisions (durable, control-owned) ------------------

    async def reserve_decision_round(self, session_id: str) -> RuntimeSession:
        """Reserve one durable decision round before the orchestrator is invoked.

        Exhaustion moves the session to FAILED with a recorded reason in the
        same put; it never parks the session at a gate (ADR-0014 D6/D7).
        """

        session = await self.get_session(session_id)
        now = _now()
        decision_bookkeeping.reserve_round(
            session,
            now=now,
            invalid_transition=self._raise_invalid_transition,
        )
        await self._sessions.put(session)
        if session.status is SessionStatus.FAILED:
            await self._events.session_transition(
                session.id,
                session=session,
                status=SessionStatus.FAILED,
            )
        return session.model_copy(deep=True)

    async def commit_orchestrator_decision(
        self,
        session_id: str,
        decision: OrchestratorDecision,
        *,
        completion_gate_result: GateResult | None = None,
        expected_session_version: int | None = None,
    ) -> RuntimeSession:
        """Apply one orchestrator decision and its fact in a single put.

        Any refusal raises before the put, so a refused decision writes
        nothing; its round was already consumed by ``reserve_decision_round``.
        """

        session = await self.get_session(session_id)
        if (
            expected_session_version is not None
            and session.version != expected_session_version
        ):
            raise SessionStoreConflictError(
                f"session {session_id!r} changed after decision preview: "
                f"expected={expected_session_version}, stored={session.version}"
            )
        now = _now()
        applied = decision_bookkeeping.admit_decision(session, decision)
        if decision.revision is not None:
            admission = self._goal_workflow_admission
            if admission is None:
                raise ValueError("goal workflow admission is not configured")
            try:
                admission(decision.revision)
                validate_workflow_blueprint(decision.revision.blueprint)
                validate_workflow_execution_authority(
                    decision.revision.blueprint, session.orchestration,
                )
            except WorkflowAdmissionError as exc:
                raise DecisionRefusedError(str(exc)) from exc
            if decision.revision.goal != session.goal:
                raise DecisionRefusedError(
                    "orchestrator revision cannot change the session goal"
                )
        recipe_analysis = admit_recipe_revision(session, decision)
        decision_id = new_decision_id()
        renewed_keys: set[str] = set()
        gate_node: NodeState | None = None
        gate_attempt: NodeAttempt | None = None
        gate: Gate | None = None
        reason = ""
        if applied.gate_id is not None:
            gate, gate_node = gate_bookkeeping.find_gate(session, applied.gate_id)
            gate_attempt = self._stopped_attempt(gate_node, gate)
            if decision.resolution is None:
                raise InvalidTransitionError("admitted gate decision lost its resolution")
            reason = self._apply_resolution(
                session,
                gate_node,
                gate_attempt,
                gate,
                resolution=decision.resolution,
                decision_id=decision_id,
                now=now,
            )
            if decision.resolution in {NodeResolution.REDO, NodeResolution.REPLACE}:
                renewed_keys.add(gate_node.key)
        if decision.revision is not None:
            revision_summary = self._apply_workflow_revision(
                session,
                WorkflowRevision(
                    expected_base_digest=decision.expected_base_digest,
                    revised_blueprint=decision.revision.blueprint,
                    reason=decision.reason,
                    feedback_refs=decision.feedback_refs,
                ),
                goal_plan_annotations=decision.revision.plan_annotations,
                analysis=recipe_analysis,
            )
            session.recipe_instances = decision.revision.recipe_instances
            renewed_keys.update(revision_summary.added_node_keys)
            renewed_keys.update(revision_summary.requeued_node_keys)
        decision_bookkeeping.check_resolution_effect(session, decision)
        if decision.complete is not None:
            if completion_gate_result is None:
                raise DecisionRefusedError("complete requires its session gate result")
            self._apply_session_completion(
                session, decision.complete, completion_gate_result, now=now
            )
        self._renew_assignments(session, renewed_keys, decision_id)
        fact = decision_bookkeeping.record_fact(
            session,
            decision,
            decision_id=decision_id,
            kind=applied.kind,
            gate=gate,
            now=now,
        )
        if gate_attempt is not None:
            self._require_decision_fact(session, gate_attempt)
        session.updated_at = now
        await self._sessions.put(session)
        if gate_node is not None and gate_attempt is not None and gate is not None:
            await self._emit_decision_commit(
                session,
                gate_node,
                gate_attempt,
                gate,
                fact,
                reason=reason,
            )
        if decision.complete is not None:
            await self._events.session_transition(
                session.id,
                session=session,
                status=SessionStatus.COMPLETED,
            )
        return session.model_copy(deep=True)

    # ---- idempotency ledger (durable, control-owned) ----------------------

    async def claim_idempotency_key(
        self,
        session_id: str,
        key: str,
        *,
        kind: str = "",
        detail: dict[str, Any] | None = None,
    ) -> bool:
        """Atomically claim an idempotency ``key`` for a session (S4c).

        Returns ``True`` if the key was newly claimed — the caller OWNS the unit
        of side effect and should apply it. Returns ``False`` if the key was
        already processed — a duplicate delivery / re-delivery is replaying an
        effect that already happened, so the caller must SKIP it.

        The ledger is durable (persisted on ``RuntimeSession``) and control-owned
        (only ``SessionService`` writes it), so dedupe survives worker restart
        and respects the single-writer rule (AGENTS.md §3).
        """

        if not key:
            raise ValueError("idempotency key must not be empty")
        session = await self.get_session(session_id)
        if key in session.processed_idempotency_keys:
            return False
        session.processed_idempotency_keys[key] = IdempotencyRecord(
            key=key,
            kind=kind,
            detail=dict(detail or {}),
        )
        session.updated_at = _now()
        await self._sessions.put(session)
        return True

    async def is_idempotency_key_processed(
        self, session_id: str, key: str
    ) -> bool:
        """Return whether ``key`` has already been claimed for a session (S4c)."""

        session = await self.get_session(session_id)
        return key in session.processed_idempotency_keys

    # ---- query -------------------------------------------------------------

    async def get_node(self, session_id: str, node_key: str) -> NodeState:
        session = await self.get_session(session_id)
        return self._require_node(session, node_key)

    async def get_latest_gate(self, session_id: str, node_key: str) -> Gate | None:
        node = await self.get_node(session_id, node_key)
        return node.latest_gate()

    # ---- execution episode commit -----------------------------------------

    async def validate_execution_outcome(
        self,
        session_id: str,
        outcome: ExecutionEpisodeOutcome,
    ) -> ExecutionOutcomePreview:
        """Validate an occurrence and return the exact immutable gate snapshot."""

        session = await self.get_session(session_id)
        admission = validate_episode_outcome(session, outcome, as_of=_now())
        return ExecutionOutcomePreview(
            admission=admission,
            session=session.model_copy(deep=True),
        )

    async def validate_child_execution_outcome(
        self,
        session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        outcome: ExecutionEpisodeOutcome,
    ) -> ChildExecutionOutcomePreview:
        """Validate a child occurrence and freeze the snapshot used by Gate."""

        session = await self.get_session(session_id)
        admission = validate_child_episode_outcome(
            session,
            interaction_id,
            turn_index,
            outcome,
            as_of=_now(),
        )
        return ChildExecutionOutcomePreview(
            admission=admission,
            session=session.model_copy(deep=True),
        )

    async def commit_child_execution_outcome(
        self,
        session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        outcome: ExecutionEpisodeOutcome,
        gate_result: GateResult,
        expected_session_version: int,
        decision: CoordinationDecision | None = None,
    ) -> DurableTurn:
        """Commit one child outcome, GateResult, result message, and turn once.

        ``decision`` (PLAN-20260809-001 WP2a) is the coordinator's typed
        coordination decision; it is validated and appended by the durable
        bookkeeping in the same write as the turn.
        """

        session = await self.get_session(session_id)
        if session.version != expected_session_version:
            raise SessionStoreConflictError(
                f"session {session_id!r} changed after child gate evaluation: "
                f"expected={expected_session_version}, stored={session.version}"
            )
        admission = validate_child_episode_outcome(
            session,
            interaction_id,
            turn_index,
            outcome,
            as_of=_now(),
        )
        interaction = session.durable_interactions[interaction_id]
        turn = interaction.turn_by_index(turn_index)
        if turn is None:
            raise InvalidTransitionError("validated child turn disappeared")
        if admission.status is EpisodeAdmissionStatus.DUPLICATE:
            if turn.committed_gate_result != gate_result:
                raise InvalidTransitionError(
                    "duplicate child outcome supplied a different GateResult"
                )
            return turn.model_copy(deep=True)
        node = session.nodes[admission.snapshot.node_key]
        self._validate_child_gate_result_binding(
            session,
            node,
            admission,
            gate_result,
        )
        committed, changed = (
            durable_interaction_bookkeeping.commit_durable_child_execution(
                session,
                interaction_id=interaction_id,
                turn_index=turn_index,
                outcome=admission.snapshot,
                outcome_digest=admission.digest,
                gate_result=gate_result,
                now=_now(),
                decision=decision,
            )
        )
        if changed:
            await self._sessions.put(session)
        committed_turn = committed.turn_by_index(turn_index)
        if committed_turn is None:
            raise InvalidTransitionError("child commit omitted its durable turn")
        return committed_turn.model_copy(deep=True)

    async def commit_execution_outcome(
        self, session_id: str, outcome: ExecutionEpisodeOutcome, gate_result: GateResult, *,
        expected_session_version: int, expected_session_snapshot: RuntimeSession | None = None,
    ) -> NodeCommitResult:
        """Commit the evaluated snapshot; only exact-claim heartbeat writes may rebase."""

        for commit_round in range(3):
            try:
                return await self._commit_execution_outcome_once(
                    session_id, outcome, gate_result, expected_session_version=expected_session_version,
                    expected_session_snapshot=expected_session_snapshot,
                )
            except SessionStoreConflictError:
                current = await self.get_session(session_id)
                if (commit_round == 2 or expected_session_snapshot is None
                        or not execution_bookkeeping.same_claim_heartbeat_update(
                            expected_session_snapshot, current, execution_id=outcome.execution_id,
                            lease_token=outcome.lease_token, as_of=_now(),
                        )):
                    raise
        raise AssertionError("bounded execution commit exhausted without a result")

    async def _commit_execution_outcome_once(
        self,
        session_id: str,
        outcome: ExecutionEpisodeOutcome,
        gate_result: GateResult,
        *,
        expected_session_version: int,
        expected_session_snapshot: RuntimeSession | None = None,
    ) -> NodeCommitResult:
        """Commit outcome, GateResult, authorization, and transition in one put."""

        session = await self.get_session(session_id)
        if session.version != expected_session_version and not (
            expected_session_snapshot is not None
            and expected_session_snapshot.version == expected_session_version
            and execution_bookkeeping.same_claim_heartbeat_update(
                expected_session_snapshot, session, execution_id=outcome.execution_id,
                lease_token=outcome.lease_token, as_of=_now(),
            )
        ):
            raise SessionStoreConflictError(
                f"session {session_id!r} changed after gate evaluation: "
                f"expected={expected_session_version}, stored={session.version}"
            )
        admission = validate_episode_outcome(session, outcome, as_of=_now())
        attempt, node = execution_bookkeeping.find_attempt_by_id(
            session,
            admission.attempt_id,
        )
        if admission.status is EpisodeAdmissionStatus.DUPLICATE:
            return self._duplicate_node_commit_result(
                session,
                node,
                attempt,
                gate_result,
            )
        self._validate_gate_result_binding(
            session,
            node,
            admission,
            gate_result,
        )

        snapshot = ExecutionEpisodeOutcome.model_validate_json(
            admission.snapshot.canonical_json()
        )
        authorization = self._authorization_from_gate_result(gate_result)
        now = _now()
        attempt.admitted_outcome_digest = admission.digest
        attempt.admitted_outcome = snapshot
        attempt.committed_gate_result = gate_result
        attempt.transition_authorizations.append(authorization)
        attempt.output = {
            **attempt.output,
            **snapshot.report.persisted_output(),
        }
        attempt.error = snapshot.report.error

        durable_gate: Gate | None = None
        released_lease_owner = attempt.lease_owner
        route = gate_route(gate_result, session.orchestration)
        if route is GateRoute.LEGALITY_FAILED:
            self._commit_failed_execution(
                session,
                node,
                error=(
                    snapshot.report.error
                    or snapshot.proposed_transitions[0].reason
                    or self._gate_failure_message(gate_result)
                ),
                now=now,
            )
        elif route is not GateRoute.AUTHORIZED:
            # R2-R4 and R5a: the node stops for its decider.
            durable_gate = gate_bookkeeping.record_gate(
                node,
                result=gate_result,
                now=now,
            )
            execution_bookkeeping.clear_execution_lease(attempt)
            self._node_transition(node, NodeStatus.PENDING_GATE)
            session_lifecycle.transition_session(
                session,
                SessionStatus.WAITING_GATE,
                now=now,
                invalid_transition=self._raise_invalid_transition,
            )
        else:
            proposal = snapshot.proposed_transitions[0]
            if proposal.kind is ProposedTransitionKind.COMPLETE:
                self._node_transition(node, NodeStatus.COMPLETED)
                completed = node_lifecycle.complete_running_attempt(
                    node,
                    output=snapshot.report.persisted_output(),
                    now=now,
                    transition_attempt=self._attempt_transition,
                )
                if completed is None:
                    raise InvalidTransitionError(
                        "complete proposal has no running execution"
                    )
            elif proposal.kind is ProposedTransitionKind.FAIL:
                # Declared sessions only (autonomous FAIL is R5a): a failed node
                # ends the session by the recipe rule, not by a gate judgment.
                self._commit_failed_execution(
                    session,
                    node,
                    error=proposal.reason or snapshot.report.error or "execution failed",
                    now=now,
                )
            else:
                aborted = node_lifecycle.abort_and_requeue_node(
                    node,
                    reason=proposal.reason or "execution requested requeue",
                    now=now,
                    transition_attempt=self._attempt_transition,
                    transition_node=self._node_transition,
                )
                if aborted is None:
                    raise InvalidTransitionError(
                        "requeue proposal has no running execution"
                    )

        node.updated_at = now
        session.updated_at = now
        await self._sessions.put(session)
        await self._emit_execution_commit(
            session,
            node,
            attempt,
            durable_gate,
            released_lease_owner=released_lease_owner,
        )
        return NodeCommitResult(
            session=session.model_copy(deep=True),
            node=node.model_copy(deep=True),
            attempt=attempt.model_copy(deep=True),
            gate=durable_gate.model_copy(deep=True) if durable_gate else None,
            duplicate=False,
        )

    async def validate_session_transition(
        self,
        session_id: str,
        proposal: SessionTransitionProposal,
    ) -> SessionTransitionPreview:
        """Validate a session proposal without mutating durable state."""

        session = await self.get_session(session_id)
        if session.committed_session_transition is not None:
            if session.committed_session_transition.proposal != proposal:
                raise InvalidTransitionError(
                    "session already has a different terminal transition proposal"
                )
            return SessionTransitionPreview(
                proposal=proposal,
                session=session.model_copy(deep=True),
            )
        self._validate_session_transition_proposal(session, proposal)
        return SessionTransitionPreview(
            proposal=proposal,
            session=session.model_copy(deep=True),
        )

    async def commit_session_transition(
        self,
        session_id: str,
        proposal: SessionTransitionProposal,
        gate_result: GateResult,
        *,
        expected_session_version: int,
    ) -> RuntimeSession:
        """Atomically commit one gate-authorized terminal session proposal."""

        session = await self.get_session(session_id)
        if session.version != expected_session_version:
            raise SessionStoreConflictError(
                f"session {session_id!r} changed after session gate evaluation: "
                f"expected={expected_session_version}, stored={session.version}"
            )
        if session.committed_session_transition is not None:
            committed = session.committed_session_transition
            if committed.proposal != proposal or committed.gate_result != gate_result:
                raise InvalidTransitionError(
                    "session already has a different terminal transition commit"
                )
            return session.model_copy(deep=True)

        if session.orchestration is SessionOrchestration.AUTONOMOUS:
            raise InvalidTransitionError(
                "autonomous session completes only with an admitted orchestrator decision"
            )
        self._apply_session_completion(session, proposal, gate_result, now=_now())
        await self._sessions.put(session)
        await self._events.session_transition(
            session.id,
            session=session,
            status=SessionStatus.COMPLETED,
        )
        return session.model_copy(deep=True)

    def _apply_session_completion(
        self,
        session: RuntimeSession,
        proposal: SessionTransitionProposal,
        gate_result: GateResult,
        *,
        now: datetime,
    ) -> None:
        self._validate_session_transition_proposal(session, proposal)
        if (
            not isinstance(gate_result.subject, SessionGateSubject)
            or gate_result.subject.session_id != session.id
            or gate_result.subject.proposal != proposal
            or gate_result.proposal_digest != proposal.canonical_digest()
            or gate_result.gate_policy != BUILTIN_SESSION_TRANSITION_POLICY
            or gate_result.disposition is not GateDisposition.AUTHORIZE_PROPOSAL
        ):
            raise InvalidTransitionError(
                "GateResult does not authorize this session transition proposal"
            )
        summary_output: dict[str, Any] = {}
        for key in proposal.result_nodes:
            attempt = session.nodes[key].latest_attempt()
            if attempt is None:
                raise InvalidTransitionError(f"result node {key!r} has no current execution")
            execution_bookkeeping.validate_execution_snapshot(session, attempt, require_current=True)
            summary_output[key] = execution_bookkeeping.committed_execution_facts(
                session, attempt.id, require_authorized=True,
            ).report.persisted_output()
        authorization = TransitionAuthorization(
            scope=TransitionAuthorizationScope.SESSION,
            source=TransitionAuthorizationSource.GATE_RESULT,
            session_id=session.id,
            proposal_digest=proposal.canonical_digest(),
            gate_result_id=gate_result.id,
            workflow_version=proposal.workflow_version,
            workflow_digest=proposal.workflow_digest,
        )
        session.committed_session_transition = SessionTransitionCommit(
            proposal=proposal,
            gate_result=gate_result,
            authorization=authorization,
        )
        session.summary_output = summary_output
        session_lifecycle.transition_session(
            session,
            SessionStatus.COMPLETED,
            now=now,
            invalid_transition=self._raise_invalid_transition,
        )

    def _validate_session_transition_proposal(
        self,
        session: RuntimeSession,
        proposal: SessionTransitionProposal,
    ) -> None:
        if session.status is not SessionStatus.RUNNING:
            raise InvalidTransitionError(
                "session transition proposal requires a running session"
            )
        if proposal.session_id != session.id:
            raise InvalidTransitionError("session proposal targets a different session")
        if (
            proposal.workflow_version != session.workflow_version
            or proposal.workflow_digest != session.workflow_digest
        ):
            raise InvalidTransitionError(
                "session proposal workflow identity is stale or mismatched"
            )
        expected_refs = self._committed_node_transition_refs(session)
        if proposal.committed_nodes != expected_refs:
            raise InvalidTransitionError(
                "session proposal does not exactly cover committed node transitions"
            )
        # Every result node is a committed COMPLETED blueprint node (checked
        # above for the whole blueprint); a non-empty workflow names at least one.
        blueprint_keys = {spec.key for spec in session.workflow_blueprint.nodes}
        results = proposal.result_nodes
        if (blueprint_keys and not results) or len(set(results)) != len(results):
            raise DecisionRefusedError("completion must name distinct result nodes")
        unknown = [key for key in results if key not in blueprint_keys]
        if unknown:
            raise DecisionRefusedError(f"result nodes {unknown} are not in the workflow")
        if session.orchestration is SessionOrchestration.DECLARED:
            expected_results = declared_result_nodes(session.workflow_blueprint)
            if results != expected_results:
                raise DecisionRefusedError(
                    "declared completion result_nodes must match the admitted workflow"
                )

    @staticmethod
    def _committed_node_transition_refs(
        session: RuntimeSession,
    ) -> tuple[CommittedNodeTransitionRef, ...]:
        refs: list[CommittedNodeTransitionRef] = []
        for spec in session.workflow_blueprint.nodes:
            node = session.nodes[spec.key]
            if node.status is not NodeStatus.COMPLETED:
                raise InvalidTransitionError(
                    f"node {node.key!r} is not committed COMPLETED"
                )
            attempt = node.latest_attempt()
            if (
                attempt is None
                or attempt.admitted_outcome_digest is None
                or attempt.committed_gate_result is None
                or not attempt.transition_authorizations
            ):
                raise InvalidTransitionError(
                    f"node {node.key!r} lacks committed transition evidence"
                )
            execution_bookkeeping.validate_execution_snapshot(session, attempt, require_current=True)
            execution_bookkeeping.committed_execution_facts(session, attempt.id, require_authorized=True)
            authorization = attempt.transition_authorizations[-1]
            refs.append(
                CommittedNodeTransitionRef(
                    node_key=node.key,
                    execution_id=attempt.id,
                    outcome_digest=attempt.admitted_outcome_digest,
                    gate_result_id=attempt.committed_gate_result.id,
                    transition_authorization_digest=authorization.digest,
                )
            )
        return tuple(refs)

    def _validate_gate_result_binding(
        self,
        session: RuntimeSession,
        node: NodeState,
        admission: EpisodeAdmissionResult,
        result: GateResult,
    ) -> None:
        self._validate_mandatory_checks(session, node, admission.snapshot, result)
        proposal = admission.snapshot.proposed_transitions[0]
        subject = result.subject
        expected = (
            isinstance(subject, EpisodeGateSubject)
            and subject.session_id == session.id
            and subject.node_key == node.key
            and subject.execution_id == admission.attempt_id
            and subject.trace_id == admission.snapshot.trace_id
            and subject.outcome_digest == admission.digest
            and subject.proposal == proposal
            and result.proposal_digest == proposal.canonical_digest()
        )
        if not expected:
            raise InvalidTransitionError(
                "GateResult identity does not match the admitted outcome proposal"
            )
        persisted_policy = session.workflow_blueprint.node_spec(node.key).gate_policy
        if result.gate_policy != persisted_policy:
            raise InvalidTransitionError(
                "GateResult policy does not match the persisted node policy"
            )

    def _validate_child_gate_result_binding(
        self,
        session: RuntimeSession,
        node: NodeState,
        admission: ChildEpisodeAdmissionResult,
        result: GateResult,
    ) -> None:
        self._validate_mandatory_checks(session, node, admission.snapshot, result)
        proposal = admission.snapshot.proposed_transitions[0]
        subject = result.subject
        expected = (
            isinstance(subject, EpisodeGateSubject)
            and subject.session_id == session.id
            and subject.node_key == node.key
            and subject.execution_id == admission.attempt_id
            and subject.trace_id == admission.snapshot.trace_id
            and subject.outcome_digest == admission.digest
            and subject.proposal == proposal
            and result.proposal_digest == proposal.canonical_digest()
        )
        if not expected:
            raise InvalidTransitionError(
                "GateResult identity does not match the child outcome proposal"
            )
        interaction = session.durable_interactions[admission.interaction_id]
        turn = interaction.turn_by_index(admission.turn_index)
        if turn is None:
            raise InvalidTransitionError("child GateResult turn disappeared")
        if result.gate_policy != turn.gate_policy:
            raise InvalidTransitionError(
                "GateResult policy does not match the persisted child policy"
            )

    @staticmethod
    def _validate_mandatory_checks(
        session: RuntimeSession, node: NodeState,
        outcome: ExecutionEpisodeOutcome, result: GateResult,
    ) -> None:
        if any(check not in result.evaluator_results
               for check in mandatory_episode_checks(session, node.key, outcome)):
            raise InvalidTransitionError("GateResult omits mandatory episode checks")

    def _duplicate_node_commit_result(
        self,
        session: RuntimeSession,
        node: NodeState,
        attempt: NodeAttempt,
        result: GateResult,
    ) -> NodeCommitResult:
        execution_bookkeeping.committed_execution_facts(session, attempt.id, require_authorized=False)
        if attempt.committed_gate_result is None:
            raise InvalidTransitionError(
                "execution outcome was admitted without an atomic transition commit"
            )
        if attempt.committed_gate_result != result:
            raise InvalidTransitionError(
                "duplicate execution supplied a different GateResult"
            )
        if not attempt.transition_authorizations:
            raise InvalidTransitionError(
                "committed execution is missing TransitionAuthorization"
            )
        gate = next(
            (
                item
                for item in node.gates
                if item.result.id == attempt.committed_gate_result.id
            ),
            None,
        )
        return NodeCommitResult(
            session=session.model_copy(deep=True),
            node=node.model_copy(deep=True),
            attempt=attempt.model_copy(deep=True),
            gate=gate.model_copy(deep=True) if gate else None,
            duplicate=True,
        )

    @staticmethod
    def _authorization_from_gate_result(
        result: GateResult,
    ) -> TransitionAuthorization:
        if not isinstance(result.subject, EpisodeGateSubject):
            raise InvalidTransitionError(
                "node transition requires an episode GateResult"
            )
        subject = result.subject
        return TransitionAuthorization(
            source=TransitionAuthorizationSource.GATE_RESULT,
            session_id=subject.session_id,
            node_key=subject.node_key,
            execution_id=subject.execution_id,
            outcome_digest=subject.outcome_digest,
            proposal_digest=result.proposal_digest,
            gate_result_id=result.id,
        )

    @staticmethod
    def _authorization_from_decision(
        session: RuntimeSession,
        attempt: NodeAttempt,
        gate: Gate,
        decision_id: str,
    ) -> TransitionAuthorization:
        if attempt.admitted_outcome_digest is None:
            raise InvalidTransitionError("gate decision has no admitted outcome")
        return TransitionAuthorization(
            source=TransitionAuthorizationSource.DECISION,
            session_id=session.id,
            node_key=gate.node_key,
            execution_id=attempt.id,
            outcome_digest=attempt.admitted_outcome_digest,
            proposal_digest=gate.result.proposal_digest,
            gate_result_id=gate.result.id,
            decision_id=decision_id,
        )

    @staticmethod
    def _validate_decision_target(attempt: NodeAttempt, gate: Gate) -> None:
        if (
            gate.result.disposition is not GateDisposition.SAFETY_HALT
            and not gate.execution_failed
        ):
            raise InvalidTransitionError("gate decision must target a stop")
        if attempt.status is not AttemptStatus.RUNNING:
            raise InvalidTransitionError("gate decision execution is not running")
        if attempt.committed_gate_result != gate.result:
            raise InvalidTransitionError(
                "gate decision does not target the committed GateResult"
            )

    def _commit_failed_execution(
        self,
        session: RuntimeSession,
        node: NodeState,
        *,
        error: str,
        now: datetime,
    ) -> None:
        self._node_transition(node, NodeStatus.FAILED)
        failed = node_lifecycle.fail_running_attempt(
            node,
            error=error,
            now=now,
            transition_attempt=self._attempt_transition,
        )
        if failed is None:
            raise InvalidTransitionError("failure transition has no running execution")
        # Reached only from R1, a declared R5 FAIL, or a fail_session decision
        # (ADR-0016); an autonomous FAIL first stops for the orchestrator (R5a).
        session_lifecycle.transition_session(
            session,
            SessionStatus.FAILED,
            now=now,
            invalid_transition=self._raise_invalid_transition,
        )
        session.error_message = error

    def _resume_waiting_session(
        self,
        session: RuntimeSession,
        *,
        now: datetime,
    ) -> None:
        session_lifecycle.transition_session(
            session,
            SessionStatus.RESUMING,
            now=now,
            invalid_transition=self._raise_invalid_transition,
        )
        session_lifecycle.transition_session(
            session,
            SessionStatus.RUNNING,
            now=now,
            invalid_transition=self._raise_invalid_transition,
        )

    @staticmethod
    def _gate_failure_message(result: GateResult) -> str:
        halted = next(
            item
            for item in result.evaluator_results
            if item.status is not CheckStatus.PASSED
        )
        return (
            f"gate {halted.evaluator_ref} {halted.category.value} "
            f"{halted.status.value}: {halted.reason_code}"
        )

    async def _emit_execution_commit(
        self,
        session: RuntimeSession,
        node: NodeState,
        attempt: NodeAttempt,
        gate: Gate | None,
        *,
        released_lease_owner: str | None,
    ) -> None:
        if released_lease_owner is not None:
            await self._events.execution_lease_released(
                session.id,
                attempt=attempt,
                owner=released_lease_owner,
            )
        if gate is not None:
            await self._events.gate_recorded(
                session.id,
                node=node,
                gate_id=gate.id,
                gate_name=gate.name,
                outcome=(
                    gate.halting_fact.status.value
                    if gate.halting_fact is not None
                    else "execution_failed"
                ),
            )
            await self._events.node_transition(
                session.id,
                node=node,
                status=NodeStatus.PENDING_GATE,
            )
            await self._events.session_transition(
                session.id,
                session=session,
                status=SessionStatus.WAITING_GATE,
            )
            return
        if node.status is NodeStatus.COMPLETED:
            await self._events.node_execution_completed(
                session.id,
                node_key=node.key,
                attempt=attempt,
                has_output=bool(attempt.output),
            )
            await self._events.node_completed(
                session.id,
                node=node,
                has_output=bool(attempt.output),
            )
        elif node.status is NodeStatus.FAILED:
            error = attempt.error or session.error_message or "execution failed"
            await self._events.node_execution_failed(
                session.id,
                node_key=node.key,
                attempt=attempt,
                error=error,
            )
            await self._events.node_failed(
                session.id,
                node=node,
                error=error,
            )
            await self._events.session_transition(
                session.id,
                session=session,
                status=SessionStatus.FAILED,
            )
        elif node.status is NodeStatus.QUEUED:
            reason = attempt.error or "execution requested requeue"
            await self._events.node_execution_aborted(
                session.id,
                node_key=node.key,
                attempt=attempt,
                reason=reason,
            )
            await self._events.node_revised(
                session.id,
                node=node,
                reason=reason,
            )

    async def _emit_decision_commit(
        self,
        session: RuntimeSession,
        node: NodeState,
        attempt: NodeAttempt,
        gate: Gate,
        decision: DecisionFact,
        *,
        reason: str,
    ) -> None:
        await self._events.decision_applied(
            session.id,
            node=node,
            fact=decision,
            target_node_status=node.status.value,
        )
        if node.status is NodeStatus.COMPLETED:
            await self._events.node_execution_completed(
                session.id,
                node_key=node.key,
                attempt=attempt,
                has_output=bool(attempt.output),
            )
            await self._events.node_completed(
                session.id,
                node=node,
                has_output=bool(attempt.output),
            )
        elif node.status is NodeStatus.QUEUED:
            await self._events.node_execution_aborted(
                session.id,
                node_key=node.key,
                attempt=attempt,
                actor=decision.actor,
                reason=reason,
            )
            await self._events.node_revised(
                session.id,
                node=node,
                actor=decision.actor,
                reason=reason,
            )
        else:
            error = attempt.error or f"gate {gate.name} rejected"
            await self._events.node_execution_failed(
                session.id,
                node_key=node.key,
                attempt=attempt,
                error=error,
            )
            await self._events.node_failed(
                session.id,
                node=node,
                error=error,
            )
            await self._events.session_transition(
                session.id,
                session=session,
                status=SessionStatus.FAILED,
            )

    # ---- internal helpers --------------------------------------------------

    async def _session_transition(
        self, session_id: str, to_: SessionStatus
    ) -> RuntimeSession:
        session = await self.get_session(session_id)
        session_lifecycle.transition_session(
            session,
            to_,
            now=_now(),
            invalid_transition=self._raise_invalid_transition,
        )
        await self._sessions.put(session)
        await self._events.session_transition(
            session_id,
            session=session,
            status=to_,
        )
        return session

    def _node_transition(self, node: NodeState, to_: NodeStatus) -> None:
        if not is_valid_node_transition(node.status, to_):
            raise InvalidTransitionError(
                f"node {node.key!r}: cannot move {node.status} → {to_}"
            )
        node.status = to_
        node.updated_at = _now()

    def _attempt_transition(self, attempt: NodeAttempt, to_: AttemptStatus) -> None:
        if not is_valid_attempt_transition(attempt.status, to_):
            raise InvalidTransitionError(
                f"attempt {attempt.id}: cannot move {attempt.status} → {to_}"
            )
        attempt.status = to_

    @staticmethod
    def _raise_invalid_transition(message: str) -> None:
        raise InvalidTransitionError(message)

    @staticmethod
    def _require_node(session: RuntimeSession, node_key: str) -> NodeState:
        node = session.nodes.get(node_key)
        if node is None:
            raise NodeNotFoundError(f"{session.id}/{node_key}")
        return node

    @staticmethod
    def _find_running_attempt(
        node: NodeState, execution_id: str | None
    ) -> NodeAttempt | None:
        if execution_id is not None:
            for attempt in node.attempts:
                if attempt.id == execution_id:
                    return attempt if attempt.status is AttemptStatus.RUNNING else None
            return None
        latest = node.latest_attempt()
        if latest is not None and latest.status is AttemptStatus.RUNNING:
            return latest
        return None

    @staticmethod
    def is_execution_lease_live(
        attempt: NodeAttempt,
        *,
        as_of: datetime | None = None,
    ) -> bool:
        return execution_bookkeeping.is_execution_lease_live(
            attempt, as_of=as_of or _now()
        )
