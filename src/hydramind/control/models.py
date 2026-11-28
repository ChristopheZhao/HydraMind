"""Pydantic data models for the control plane.

These are the wire types used by SessionService, ControlPlane, and (after S4)
OrchestratorAgent. They are intentionally vendor-neutral and persistence-neutral
— Pydantic models, not ORM rows.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hydramind.control.episode_contracts import (
    AgentReport as AgentReport,
)
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    ExecutionReceipt,
    ProposedTransitionKind,
    SessionTransitionProposal,
)
from hydramind.control.episode_contracts import (
    FeedbackRecord as FeedbackRecord,
)
from hydramind.control.episode_contracts import (
    VerifierResult as VerifierResult,
)
from hydramind.control.gate_contracts import (
    CheckStatus,
    EpisodeGateSubject,
    GateDisposition,
    GateEvaluatorResult,
    GateResult,
    NodeGatePolicy,
    canonical_contract_digest,
)
from hydramind.control.gate_routes import GateRoute
from hydramind.control.states import (
    AttemptStatus,
    DecisionActorKind,
    EffectRequestStatus,
    ExecutionLeaseMode,
    NodeResolution,
    NodeStatus,
    OrchestratorDecisionKind,
    OrchestratorDecisionTrigger,
    SessionOrchestration,
    SessionStatus,
    ToolExecutionStatus,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def new_decision_id() -> str:
    return _new_id("dec")


class WorkflowNodeSpec(BaseModel):
    """One node in a workflow blueprint."""

    model_config = ConfigDict(frozen=True, strict=True)

    key: str = Field(..., description="Stable node identifier within the workflow.")
    role: str = Field(..., description="Logical role (e.g. 'planner', 'writer').")
    description: str = ""
    requires: tuple[str, ...] = Field(
        default=(),
        description="Other node keys that must complete before this one.",
    )
    goal_quality_target: bool = False
    gate_policy: NodeGatePolicy | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class WorkflowBlueprint(BaseModel):
    """Static description of a workflow's nodes. Supplied by user code.

    The reference project hard-coded this as DEFAULT_NODE_BLUEPRINT. In
    HydraMind it is always external configuration.
    """

    model_config = ConfigDict(frozen=True, strict=True)

    name: str
    version: str = "1"
    nodes: tuple[WorkflowNodeSpec, ...]
    result_nodes: tuple[str, ...] | None = None
    max_steps: int | None = Field(default=None, ge=1)
    max_tool_rounds: int | None = Field(default=None, ge=1)
    max_concurrency: int | None = Field(default=None, ge=1)

    def node_spec(self, key: str) -> WorkflowNodeSpec:
        for n in self.nodes:
            if n.key == key:
                return n
        raise KeyError(f"node spec {key!r} not in blueprint {self.name!r}")


class EffectiveExecutionProfile(BaseModel):
    """Immutable identity for execution-affecting inputs fixed at admission."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    # v2 (ADR-0014 M1): max_auto_repairs replaced by the decision-round budget.
    # Persisted v1 profiles carry max_auto_repairs and fail validation (closed).
    identity_version: Literal["2"] = "2"
    external_prompt_identity: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    enable_episodic_memory: bool | None = None
    enable_agent_memory: bool | None = None
    memory_store_kind: str | None = None
    memory_store_path: str | None = None
    max_tool_rounds: int | None = Field(default=None, ge=1)
    max_steps: int | None = Field(default=None, ge=1)
    max_concurrency: int | None = Field(default=None, ge=1)
    max_decision_rounds: int | None = Field(default=None, ge=1)
    decision_rounds_threshold: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate_decision_budget(self) -> EffectiveExecutionProfile:
        if (self.max_decision_rounds is None) != (self.decision_rounds_threshold is None):
            raise ValueError(
                "max_decision_rounds and decision_rounds_threshold are set together"
            )
        if (
            self.max_decision_rounds is not None
            and self.decision_rounds_threshold is not None
            and self.decision_rounds_threshold >= self.max_decision_rounds
        ):
            raise ValueError("decision_rounds_threshold must be below max_decision_rounds")
        return self

    @property
    def canonical_identity(self) -> str:
        """Derive identity from the value; it is never a second stored ledger."""

        return canonical_contract_digest(self.model_dump(mode="json"))


class GoalArtifactQualityContract(BaseModel):
    """Typed quality contract for a goal artifact's final content."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_length: int = 0
    required_sections: tuple[str, ...] = ()
    min_reference_urls: int = 0
    min_image_refs: int = 0
    min_local_image_refs: int = 0
    local_asset_refs_under_artifact_root: bool = True


class TaskContract(BaseModel):
    """Delivery contract for a goal-derived task.

    The contract describes what a task must satisfy. It is data carried through
    planning/control surfaces; evaluators decide how to verify it.
    """

    model_config = ConfigDict(frozen=True)

    objective: str = ""
    acceptance_criteria: tuple[str, ...] = ()
    expected_artifacts: tuple[str, ...] = ()
    negative_cases: tuple[str, ...] = ()
    verifier_refs: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)
    quality_contract: GoalArtifactQualityContract | None = None


class EffectRequestScope(BaseModel):
    """Typed tool-contract scope stored separately from request identity."""

    model_config = ConfigDict(frozen=True, strict=True)

    risk_class: str = Field(min_length=1)
    side_effect_class: str = Field(min_length=1)
    idempotency_scope: str = Field(min_length=1)


class EffectRequest(BaseModel):
    """Authoritative Control-owned record for one tool effect request."""

    request_id: str
    session_id: str
    node_key: str
    execution_id: str
    assignment_id: str | None = Field(default=None, min_length=1)
    tool_call_id: str
    tool_name: str
    round_no: int = Field(default=0, ge=0)
    trace_id: str | None = None
    intent_digest: str
    effect_scope: EffectRequestScope
    redacted_projection: dict[str, Any] = Field(default_factory=dict)
    status: EffectRequestStatus = EffectRequestStatus.PREPARED
    result_content: str | None = None
    result_preview: dict[str, Any] = Field(default_factory=dict)
    content_length: int | None = Field(default=None, ge=0)
    error: str | None = None
    prepared_at: datetime = Field(default_factory=_utc_now)
    dispatched_at: datetime | None = None
    finished_at: datetime | None = None


class ToolExecution(BaseModel):
    """Durable control-owned record for one tool call inside a node execution."""

    id: str = Field(default_factory=lambda: _new_id("tool-exec"))
    effect_request_id: str = Field(min_length=1)
    node_key: str
    execution_id: str
    trace_id: str | None = None
    tool_call_id: str
    tool_name: str
    round_no: int = 0
    status: ToolExecutionStatus = ToolExecutionStatus.STARTED
    arguments: dict[str, Any] = Field(default_factory=dict)
    result_preview: dict[str, Any] = Field(default_factory=dict)
    is_error: bool | None = None
    content_length: int | None = None
    error: str | None = None
    started_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class InteractionLogEventKind(StrEnum):
    """Append-only control-owned native MAS interaction log event kinds."""

    INTERACTION_STARTED = "interaction_started"
    TURN_STARTED = "turn_started"
    TURN_COMPLETED = "turn_completed"
    MESSAGE_SENT = "message_sent"
    INTERACTION_COMPLETED = "interaction_completed"
    INTERACTION_FAILED = "interaction_failed"


class InteractionLogRecord(BaseModel):
    """Durable control-owned record for one native MAS interaction event."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: _new_id("interaction-log"))
    session_id: str
    node_key: str
    execution_id: str
    trace_id: str | None = None
    interaction_id: str
    team_id: str
    workspace_id: str | None = None
    event_kind: InteractionLogEventKind
    actor: str | None = None
    turn_index: int | None = Field(default=None, ge=0)
    content_preview: str | None = Field(default=None, max_length=512)
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)


class NodeAttempt(BaseModel):
    """Control-owned execution record for one node run.

    ``attempt_no`` is retry metadata. New architecture docs should refer to
    this aggregate as a node execution, not as a top-level Attempt layer.
    """

    id: str = Field(default_factory=lambda: _new_id("att"))
    node_key: str
    assignment_id: str | None = Field(default=None, min_length=1)
    node_spec_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    node_spec_snapshot: WorkflowNodeSpec | None = None
    request_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    episode_receipt: ExecutionReceipt | None = None
    episode_receipt_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    harness_id: str = Field(min_length=1)
    lease_mode: ExecutionLeaseMode
    attempt_no: int = 1
    trace_id: str | None = None
    status: AttemptStatus = AttemptStatus.RUNNING
    started_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    tool_executions: list[ToolExecution] = Field(default_factory=list)
    lease_token: str | None = None
    lease_owner: str | None = None
    last_heartbeat_at: datetime | None = None
    lease_expires_at: datetime | None = None
    admitted_outcome_digest: str | None = None
    admitted_outcome: ExecutionEpisodeOutcome | None = None
    committed_gate_result: GateResult | None = None
    transition_authorizations: list[TransitionAuthorization] = Field(
        default_factory=list
    )

    @property
    def execution_id(self) -> str:
        return self.id


NodeExecution = NodeAttempt


class Gate(BaseModel):
    """Durable stop record around one immutable GateResult.

    The result is a safety halt (R2-R4) or an authorized FAIL that an autonomous
    session hands to the orchestrator (R5a, ADR-0016). Its decision, if any, is
    the session ``DecisionFact`` naming this gate.
    """

    model_config = ConfigDict(extra="forbid")

    result: GateResult
    created_at: datetime = Field(default_factory=_utc_now)

    @model_validator(mode="after")
    def _require_stop_result(self) -> Gate:
        if self.result.disposition is not GateDisposition.SAFETY_HALT and not (
            self.execution_failed
        ):
            raise ValueError(
                "durable Gate records require a safety-halt or an authorized FAIL GateResult"
            )
        return self

    @property
    def execution_failed(self) -> bool:
        """The stop holds an authorized FAIL proposal (R5a), not a halt."""

        subject = self.result.subject
        return (
            self.result.disposition is GateDisposition.AUTHORIZE_PROPOSAL
            and isinstance(subject, EpisodeGateSubject)
            and subject.proposal.kind is ProposedTransitionKind.FAIL
        )

    @property
    def id(self) -> str:
        return self.result.id

    @property
    def node_key(self) -> str:
        return self._episode_subject().node_key

    @property
    def execution_id(self) -> str:
        return self._episode_subject().execution_id

    def _episode_subject(self) -> EpisodeGateSubject:
        if not isinstance(self.result.subject, EpisodeGateSubject):
            raise ValueError("durable node Gate cannot contain a session subject")
        return self.result.subject

    @property
    def halting_fact(self) -> GateEvaluatorResult | None:
        """The first check fact that did not pass; None for an R5a stop."""

        return next(
            (
                item
                for item in self.result.evaluator_results
                if item.status is not CheckStatus.PASSED
            ),
            None,
        )

    @property
    def name(self) -> str:
        halting = self.halting_fact
        return halting.evaluator_ref if halting is not None else "execution_failed"


class TransitionAuthorizationSource(StrEnum):
    """The immutable Control fact that authorized one durable transition."""

    GATE_RESULT = "gate_result"
    DECISION = "decision"


class TransitionAuthorizationScope(StrEnum):
    NODE = "node"
    SESSION = "session"


class TransitionAuthorization(BaseModel):
    """Typed binding from one gate fact to one committed transition.

    Callers never provide this value. ``SessionService`` creates it only after
    validating the referenced immutable result or decision fact against durable
    session, node, execution, outcome, and proposal identity.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: TransitionAuthorizationScope = TransitionAuthorizationScope.NODE
    source: TransitionAuthorizationSource
    session_id: str = Field(min_length=1)
    proposal_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    gate_result_id: str = Field(min_length=1)
    node_key: str | None = None
    execution_id: str | None = None
    outcome_digest: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    workflow_version: str | None = None
    workflow_digest: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    decision_id: str | None = None

    @property
    def digest(self) -> str:
        return canonical_contract_digest(self.model_dump(mode="json"))

    @model_validator(mode="after")
    def _validate_source(self) -> TransitionAuthorization:
        if self.source is TransitionAuthorizationSource.GATE_RESULT:
            if self.decision_id is not None:
                raise ValueError(
                    "gate-result authorization cannot reference a decision"
                )
        elif self.decision_id is None:
            raise ValueError("decision authorization requires decision_id")
        if self.scope is TransitionAuthorizationScope.NODE:
            if not self.node_key or not self.execution_id or not self.outcome_digest:
                raise ValueError(
                    "node authorization requires node/execution/outcome identity"
                )
            if self.workflow_version is not None or self.workflow_digest is not None:
                raise ValueError(
                    "node authorization cannot carry workflow identity"
                )
        else:
            if self.source is not TransitionAuthorizationSource.GATE_RESULT:
                raise ValueError(
                    "session authorization must reference a GateResult"
                )
            if not self.workflow_version or not self.workflow_digest:
                raise ValueError(
                    "session authorization requires workflow identity"
                )
            if (
                self.node_key is not None
                or self.execution_id is not None
                or self.outcome_digest is not None
            ):
                raise ValueError(
                    "session authorization cannot carry node episode identity"
                )
        return self


class SessionTransitionCommit(BaseModel):
    """Durable evidence for one authorized terminal session transition."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    proposal: SessionTransitionProposal
    gate_result: GateResult
    authorization: TransitionAuthorization


class NodeState(BaseModel):
    """Runtime state of one workflow node."""

    key: str
    assignment_id: str | None = Field(default=None, min_length=1)
    status: NodeStatus = NodeStatus.QUEUED
    attempts: list[NodeAttempt] = Field(default_factory=list)
    gates: list[Gate] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=_utc_now)

    def latest_attempt(self) -> NodeAttempt | None:
        return self.attempts[-1] if self.attempts else None

    def latest_gate(self) -> Gate | None:
        return self.gates[-1] if self.gates else None


class IdempotencyRecord(BaseModel):
    """Durable record that one non-tool idempotency key was processed (S4c).

    Tool effects use ``EffectRequest`` identity and lifecycle instead. Only
    ``SessionService`` writes these records (single-writer rule, AGENTS.md §3).
    """

    model_config = ConfigDict(frozen=True)

    key: str
    kind: str = Field(
        default="",
        description="Coarse class of the deduped non-tool effect.",
    )
    claimed_at: datetime = Field(default_factory=_utc_now)
    detail: dict[str, Any] = Field(default_factory=dict)


class RecipeInstanceBinding(BaseModel):
    """Control-persisted membership of one explicitly instantiated recipe."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recipe_name: str = Field(min_length=1)
    instance_id: str = Field(min_length=1)
    node_keys: tuple[str, ...]
    entry_keys: tuple[str, ...]
    exit_keys: tuple[str, ...]


class DecisionFact(BaseModel):
    """Durable session-level record of one applied decision (ADR-0015 D3).

    Written by Control in the same put as the blueprint change, gate
    resolution or session transition it records (ADR-0014 D3a). Only an
    orchestrator decision consumes a round; a human decision has none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: _new_id("dec"), min_length=1)
    actor_kind: DecisionActorKind
    actor: str = Field(min_length=1)
    kind: OrchestratorDecisionKind
    round: int | None = Field(default=None, ge=1)
    trigger: OrchestratorDecisionTrigger | None = None
    delta_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    base_workflow_digest: str | None = None
    result_workflow_digest: str
    gate_id: str | None = None
    route: GateRoute | None = None
    proposal_digest: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    node_key: str | None = None
    resolution: NodeResolution | None = None
    accepted_checks: tuple[str, ...] = ()
    cancel_recipe_instances: tuple[str, ...] = ()
    reason: str = ""
    decided_at: datetime = Field(default_factory=_utc_now)

    @model_validator(mode="after")
    def _validate_shape(self) -> DecisionFact:
        if self.actor_kind is DecisionActorKind.ORCHESTRATOR:
            if self.round is None or self.trigger is None:
                raise ValueError("orchestrator decision fact requires round and trigger")
        else:
            if self.round is not None or self.trigger is not None:
                raise ValueError("human decision fact carries no round or trigger")
            if self.kind is not OrchestratorDecisionKind.NO_CHANGE or self.resolution is None:
                raise ValueError("human decision fact is a resolution without a plan change")
        stop = (self.gate_id, self.route, self.proposal_digest, self.node_key)
        if self.resolution is None:
            if any(item is not None for item in stop):
                raise ValueError("only a resolution names a stop")
        elif any(item is None for item in stop):
            raise ValueError("a resolution names its gate, route, proposal and node")
        if self.accepted_checks and self.resolution is not NodeResolution.ACCEPT:
            raise ValueError("only an accept names accepted checks")
        return self


class RuntimeSession(BaseModel):
    """Session-level Source of Truth. Mutated only by SessionService."""

    model_config = ConfigDict(extra="forbid")

    runtime_format: Literal["node-execution-1"]
    id: str = Field(default_factory=lambda: _new_id("sess"))
    orchestration: SessionOrchestration
    workflow_name: str
    workflow_version: str = "1"
    workflow_blueprint: WorkflowBlueprint
    workflow_digest: str
    effective_execution_profile: EffectiveExecutionProfile | None = None
    goal: dict[str, Any] | None = None
    goal_plan_annotations: dict[str, Any] = Field(default_factory=dict)
    recipe_instances: tuple[RecipeInstanceBinding, ...] = ()
    version: int = 0
    status: SessionStatus = SessionStatus.QUEUED
    nodes: dict[str, NodeState] = Field(default_factory=dict)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    summary_output: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)
    decision_rounds_used: int = Field(
        default=0,
        ge=0,
        description=(
            "Durable, control-owned count of orchestrator decision rounds "
            "reserved for this session, admitted or refused (ADR-0014 D7). "
            "Only SessionService mutates this."
        ),
    )
    decisions: list[DecisionFact] = Field(
        default_factory=list,
        description=(
            "Applied decision facts (orchestrator rounds and human decisions). "
            "Only SessionService appends, in the same put as the change it records."
        ),
    )
    processed_idempotency_keys: dict[str, IdempotencyRecord] = Field(
        default_factory=dict,
        description=(
            "Durable, control-owned dedupe ledger (S4c). Maps an idempotency "
            "key to the record of when it was first processed, so a duplicate "
            "queue delivery does not re-apply repair reservations, memory writes, "
            "or interaction turns. Tool effects use effect_requests instead."
        ),
    )
    effect_requests: dict[str, EffectRequest] = Field(
        default_factory=dict,
        description=(
            "Durable Control-owned effect request identity and lifecycle truth. "
            "Keys are opaque request ids; raw tool arguments are never stored."
        ),
    )
    committed_session_transition: SessionTransitionCommit | None = None

    @property
    def decision_rounds_remaining(self) -> int | None:
        profile = self.effective_execution_profile
        if profile is None or profile.max_decision_rounds is None:
            return None
        return max(0, profile.max_decision_rounds - self.decision_rounds_used)

    @property
    def execution_steps_used(self) -> int:
        """Total Control-admitted node execution attempts across this session."""
        return sum(len(node.attempts) for node in self.nodes.values())

    @property
    def execution_steps_remaining(self) -> int | None:
        profile = self.effective_execution_profile
        if profile is None or profile.max_steps is None:
            return None
        return max(0, profile.max_steps - self.execution_steps_used)


class HumanDecision(BaseModel):
    """A human's disposition of one stop, submitted to Control (ADR-0015 D3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision_id: str = Field(default_factory=lambda: _new_id("dec"), min_length=1)
    gate_id: str = Field(min_length=1)
    resolution: NodeResolution
    accepted_checks: tuple[str, ...] = ()
    actor: str = Field(min_length=1)
    reason: str = ""

    @property
    def content_digest(self) -> str:
        return canonical_contract_digest(self.model_dump(mode="json"))


class WorkflowRevision(BaseModel):
    """Control-owned workflow graph revision request.

    Orchestration may propose a new blueprint, but the control layer owns how
    that change is applied to a live RuntimeSession.
    """

    model_config = ConfigDict(frozen=True)

    expected_base_digest: str
    revised_blueprint: WorkflowBlueprint
    reason: str = ""
    feedback_refs: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)


class GoalWorkflowProposal(BaseModel):
    """Atomic Control input for one admitted goal and its executable workflow."""

    model_config = ConfigDict(frozen=True)

    goal: dict[str, Any]
    blueprint: WorkflowBlueprint
    plan_annotations: dict[str, Any] = Field(default_factory=dict)
    recipe_instances: tuple[RecipeInstanceBinding, ...] = ()


class OrchestratorDecision(BaseModel):
    """Typed orchestrator output for one reserved round, applied by Control.

    Control applies exactly this content in one put with its decision fact;
    it never synthesizes a requeue, replan or completion (ADR-0014 D6).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    round: int = Field(ge=1)
    trigger: OrchestratorDecisionTrigger
    expected_base_digest: str
    delta_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    revision: GoalWorkflowProposal | None = None
    cancel_recipe_instances: tuple[str, ...] = ()
    complete: SessionTransitionProposal | None = None
    gate_id: str | None = None
    resolution: NodeResolution | None = None
    accepted_checks: tuple[str, ...] = ()
    reason: str = ""
    feedback_refs: tuple[str, ...] = ()


NodeAttempt.model_rebuild()
