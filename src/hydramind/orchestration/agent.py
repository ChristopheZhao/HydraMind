"""OrchestratorAgent — drives a workflow to terminal state.

See ``docs/architecture/40-orchestration.md``. Algorithm is intentionally thin:
schedule the next ready node, run the execution harness, build a report, hand to
the control plane, and act on the resulting RuntimeDecision.
"""

from __future__ import annotations

import asyncio
import uuid
from functools import partial
from typing import Any

from hydramind.control.control_plane import ControlPlane, RuntimeDecision, RuntimeDecisionKind
from hydramind.control.episode_contracts import (
    CommittedNodeTransitionRef,
    ExecutionEpisodeOutcome,
    SessionTransitionKind,
    SessionTransitionProposal,
)
from hydramind.control.models import (
    EffectiveExecutionProfile,
    RuntimeSession,
    WorkflowBlueprint,
)
from hydramind.control.session_service import ExecutionBudgetExhaustedError
from hydramind.control.states import (
    ExecutionLeaseMode,
    NodeStatus,
    SessionOrchestration,
    SessionStatus,
)
from hydramind.control.workflow_contract import (
    declared_result_nodes as admitted_declared_result_nodes,
)
from hydramind.control.workflow_contract import (
    workflow_blueprint_digest,
)
from hydramind.harness.base import ModelHint
from hydramind.harness.provider import ModelProvider
from hydramind.observability import (
    Emitter,
    ObservationEventKind,
)
from hydramind.orchestration.agent_context import AgentPromptContextBuilder
from hydramind.orchestration.agent_execution import (
    AgentExecutionRuntime,
    new_trace_id,
)
from hydramind.orchestration.agent_invocation import (
    AgentNodeInvoker,
    NodeInvocationHandler,
    ReportBuilder,
    ToolProvider,
    default_report_builder,
    execution_request_payload,
)
from hydramind.orchestration.agent_tools import (
    AgentToolExecutor,
    ToolRunner,
)
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    ExecutionHarnessDependencies,
    ExecutionHarnessFactory,
    ProviderExecutionHarnessRuntime,
    default_execution_harness_factory,
)
from hydramind.orchestration.graph import WorkflowGraph
from hydramind.orchestration.memory_context import MemoryContextRetriever
from hydramind.orchestration.planning_contracts import (
    NodeExecutionMode,
    resolve_node_execution_mode,
)
from hydramind.orchestration.prompts import PromptLibrary
from hydramind.orchestration.subagent_spawn import SubagentSpawner
from hydramind.orchestration.verification import VerifierRunner, validate_workflow_proof_producers

__all__ = [
    "ExecutionHarnessDependencies",
    "ExecutionHarnessFactory",
    "OrchestratorAgent",
    "ReportBuilder",
    "SessionCompletionRefusedError",
    "StaticExecutionBindingError",
    "ToolProvider",
    "ToolRunner",
    "default_report_builder",
]


class SessionCompletionRefusedError(RuntimeError):
    """Session completion is not proposable from the committed node facts."""


class StaticExecutionBindingError(RuntimeError):
    """A static runtime does not match the session facts fixed at admission."""


class OrchestratorAgent:
    """User-facing entry point. Sequences execution harness → control."""

    def __init__(
        self,
        provider: ModelProvider,
        control: ControlPlane,
        workflow: WorkflowBlueprint,
        *,
        prompts: PromptLibrary | None = None,
        tool_provider: ToolProvider | None = None,
        tool_runner: ToolRunner | None = None,
        report_builder: ReportBuilder | None = None,
        verifier_runner: VerifierRunner | None = None,
        emitter: Emitter | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
        max_tool_rounds: int | None = None,
        max_steps: int | None = None,
        max_concurrency: int | None = None,
        memory_retriever: MemoryContextRetriever | None = None,
        execution_harness_factory: ExecutionHarnessFactory | None = None,
        effective_execution_profile: EffectiveExecutionProfile | None = None,
    ) -> None:
        validate_workflow_proof_producers(workflow, verifier_runner)
        has_profile = effective_execution_profile is not None
        resolved_max_tool_rounds = _resolve_budget_arg(
            "max_tool_rounds",
            explicit=max_tool_rounds,
            admitted=(
                effective_execution_profile.max_tool_rounds
                if effective_execution_profile is not None
                else None
            ),
            has_profile=has_profile,
            default=4,
        )
        resolved_max_steps = _resolve_budget_arg(
            "max_steps",
            explicit=max_steps,
            admitted=(
                effective_execution_profile.max_steps
                if effective_execution_profile is not None
                else None
            ),
            has_profile=has_profile,
            default=100,
        )
        resolved_max_concurrency = _resolve_budget_arg(
            "max_concurrency",
            explicit=max_concurrency,
            admitted=(
                effective_execution_profile.max_concurrency
                if effective_execution_profile is not None
                else None
            ),
            has_profile=has_profile,
            default=1,
            minimum=1,
        )
        self._verifier_runner = verifier_runner
        self._provider = provider
        self._control = control
        self._workflow = workflow
        self._graph = WorkflowGraph(workflow)
        self._model_hint = model_hint
        self._max_tool_rounds = resolved_max_tool_rounds
        self._max_steps = resolved_max_steps
        self._max_concurrency = resolved_max_concurrency
        self._effective_execution_profile = effective_execution_profile
        self._execution_harness_runtime = ProviderExecutionHarnessRuntime(self._provider)
        # ADR-0012: the harness DECLARES the sub-agent capability policy
        # (``execution_harness_runtime.capabilities``); ORCHESTRATION owns the
        # spawn ACT via this spawner. Durable interaction/turn state stays
        # Control-owned; the spawner performs no durable writes.
        self._subagent_spawner = SubagentSpawner.from_runtime(
            self._execution_harness_runtime
        )
        self._execution = AgentExecutionRuntime(
            provider=self._provider,
            subagent_spawner=self._subagent_spawner,
            control=self._control,
            emitter=emitter,
            model_hint=self._model_hint,
            tool_runner=tool_runner,
            report_builder=report_builder,
        )
        self._context_builder = AgentPromptContextBuilder(
            workflow=self._workflow,
            prompts=prompts or PromptLibrary(),
            memory_retriever=memory_retriever,
        )
        self._tool_executor = AgentToolExecutor(
            control=self._control,
            tool_runner=tool_runner,
            emit_trace=self._execution.emit_trace,
        )
        self._node_invoker = AgentNodeInvoker(
            execution=self._execution,
            context_builder=self._context_builder,
            tool_provider=tool_provider,
            tool_executor=self._tool_executor,
            report_builder=report_builder,
            verifier_runner=verifier_runner,
        )
        self._execution_harness = (
            execution_harness_factory or default_execution_harness_factory
        )(ExecutionHarnessDependencies(provider, emitter, resolved_max_tool_rounds))

    @property
    def workflow(self) -> WorkflowBlueprint:
        return self._workflow

    @property
    def graph(self) -> WorkflowGraph:
        return self._graph

    async def start_session(
        self,
        *,
        orchestration: SessionOrchestration,
        input_payload: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> RuntimeSession:
        return await self._control.service.create_session(
            self._workflow,
            orchestration=orchestration,
            input_payload=input_payload,
            metadata=metadata,
            effective_execution_profile=self._effective_execution_profile,
        )

    async def run_session(
        self,
        session_id: str,
        *,
        execution_owner: str | None = None,
        lease_ttl_seconds: int = 300,
        lease_heartbeat_interval_seconds: float | None = None,
    ) -> RuntimeDecision:
        """Drive the session forward until terminal or gate halt."""
        last_decision: RuntimeDecision | None = None
        has_admitted_step_budget = (
            self._effective_execution_profile is not None
            and self._effective_execution_profile.max_steps is not None
        )
        loop_bound = (
            self._max_steps * 2 + 2
            if has_admitted_step_budget
            else self._max_steps
        )
        for _ in range(loop_bound):
            session = await self._get_execution_session(session_id)
            if last_decision is not None and last_decision.kind is RuntimeDecisionKind.CONTINUE:
                # A CONTINUE is returned only for ADR-0014 D5(c) below; a stale
                # one never reports a state another writer changed.
                last_decision = None
            if session.status in {
                SessionStatus.COMPLETED,
                SessionStatus.FAILED,
                SessionStatus.CANCELLED,
            }:
                return last_decision or RuntimeDecision(
                    kind=(
                        RuntimeDecisionKind.COMPLETE
                        if session.status is SessionStatus.COMPLETED
                        else RuntimeDecisionKind.FAIL
                    ),
                    session_id=session_id,
                    node_key="",
                    # A terminal empty session uses a status-derived fallback
                    # instead of a fabricated node lookup.
                    node_status=(
                        next(iter(session.nodes.values())).status
                        if session.nodes
                        else (
                            NodeStatus.COMPLETED
                            if session.status is SessionStatus.COMPLETED
                            else NodeStatus.FAILED
                        )
                    ),
                    error=session.error_message,
                )
            if session.status is SessionStatus.WAITING_GATE:
                if last_decision is not None:
                    return last_decision
                # A re-entry (redelivery, or a run before the decision) reports
                # the durable stop Control holds; it is still waiting, not an error.
                stops = await self._control.pending_stops(session_id)
                if not stops:
                    raise RuntimeError(
                        f"session {session_id} is WAITING_GATE without an undecided stop"
                    )
                return stops[0]

            recovered = await self._control.recover_expired_node_executions(
                session_id,
                actor=execution_owner,
            )
            if recovered:
                session = await self._get_execution_session(session_id)

            recoverable = await self._control.list_recoverable_node_executions(session_id)
            ready = self._graph.ready_nodes(session)
            if not recoverable and not ready and session.orchestration is SessionOrchestration.AUTONOMOUS:
                return self._ready_set_empty(session)
            if not recoverable and not ready:
                proposal = self.session_completion_proposal(
                    session, self.declared_result_nodes(session.workflow_blueprint)
                )
                return await self._control.consume_session_transition_proposal(session_id, proposal)

            batch_limit = self._max_concurrency
            if (
                session.execution_steps_remaining is not None
                and session.execution_steps_remaining > 0
            ):
                batch_limit = min(batch_limit, session.execution_steps_remaining)
            if (
                not recoverable
                and batch_limit > 1
                and len(ready) > 1
                and not _decision_budget_near(session)
            ):
                last_decision = await self._run_concurrent_batch(
                    session_id=session_id,
                    batch_keys=ready[:batch_limit],
                    execution_owner=execution_owner,
                    lease_ttl_seconds=lease_ttl_seconds,
                    lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
                )
                if last_decision.kind is not RuntimeDecisionKind.CONTINUE:
                    return last_decision
                continue

            if recoverable:
                candidate = recoverable[0]
                node_key = candidate.node_key
                trace_id = candidate.trace_id
                if trace_id is None:
                    raise RuntimeError("recoverable actual execution has no original trace")
            else:
                node_key = ready[0]
                trace_id = new_trace_id(session_id, node_key)
            spec = session.workflow_blueprint.node_spec(node_key)
            mode = resolve_node_execution_mode(spec.config)
            prepared_request = await self._node_invoker.prepare_request(
                session=session, node_key=node_key, trace_id=trace_id,
            )
            owner = execution_owner or f"local:{uuid.uuid4().hex}"
            if recoverable:
                execution = await self._control.resume_node_execution(
                    session_id, candidate.id,
                    request_payload=execution_request_payload(prepared_request),
                    owner=owner, ttl_seconds=lease_ttl_seconds,
                )
            else:
                try:
                    execution = await self._control.open_node_execution(
                        session_id, node_key, harness_id=self._execution_harness.name,
                        lease_mode=(ExecutionLeaseMode.LEASED
                                    if execution_owner is not None or mode is NodeExecutionMode.SUBAGENT
                                    else ExecutionLeaseMode.NO_LEASE),
                        trace_id=trace_id,
                        request_payload=(execution_request_payload(prepared_request)
                                         if mode is NodeExecutionMode.SUBAGENT else None),
                        lease_owner=owner if mode is NodeExecutionMode.SUBAGENT else None,
                        lease_ttl_seconds=lease_ttl_seconds,
                    )
                except ExecutionBudgetExhaustedError as exc:
                    return RuntimeDecision(
                        kind=RuntimeDecisionKind.FAIL,
                        session_id=session_id,
                        node_key=node_key,
                        node_status=session.nodes[node_key].status,
                        error=str(exc),
                    )
                if execution_owner is not None and mode is not NodeExecutionMode.SUBAGENT:
                    execution = await self._control.grant_node_execution_lease(
                        session_id, node_key, execution.id, owner=execution_owner,
                        ttl_seconds=lease_ttl_seconds,
                    )
            lease_token = execution.lease_token

            try:
                last_decision = await self._execution.invoke_with_lease_heartbeat(
                    partial(self._invoke_and_commit,
                        session=session, node_key=node_key, agent_role=spec.role,
                        node_config=spec.config, execution_id=execution.id,
                        trace_id=trace_id, lease_token=lease_token,
                        prepared_request=prepared_request),
                    session_id=session.id, execution_id=execution.id,
                    lease_token=lease_token, lease_ttl_seconds=lease_ttl_seconds,
                    lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
                )
            except BaseException as exc:
                await self._execution.emit_trace(
                    ObservationEventKind.NODE_EXECUTION_FAILED,
                    session_id=session_id, node_key=node_key, execution_id=execution.id,
                    trace_id=trace_id, level="error",
                    detail={"error": str(exc), "error_type": type(exc).__name__,
                            "disposition": "interrupted"},
                )
                await self._control.abort_node_execution(
                    session_id, execution.id, lease_token=lease_token,
                    reason=f"{type(exc).__name__}: {exc}",
                )
                raise
            if last_decision is None:
                raise RuntimeError("execution completed without a Control decision")
            if last_decision.kind is not RuntimeDecisionKind.CONTINUE:
                return last_decision
            if _decision_budget_near(session):
                # ADR-0014 D5(c): yield after the node return so the caller
                # invokes the orchestrator while rounds remain.
                return last_decision

        raise RuntimeError(
            f"orchestrator hit max_steps={self._max_steps} without completing session {session_id}"
        )

    # ---- internal ----------------------------------------------------------

    @staticmethod
    def _ready_set_empty(session: RuntimeSession) -> RuntimeDecision:
        in_flight = [
            node.key
            for node in session.nodes.values()
            if node.status in {NodeStatus.RUNNING, NodeStatus.PENDING_GATE}
        ]
        if in_flight:
            raise RuntimeError(
                f"session {session.id} has no ready node but in-flight nodes {in_flight}"
            )
        last = max(session.nodes.values(), key=lambda node: node.updated_at, default=None)
        return RuntimeDecision(
            kind=RuntimeDecisionKind.READY_SET_EMPTY,
            session_id=session.id,
            node_key=last.key if last is not None else "",
            node_status=last.status if last is not None else NodeStatus.QUEUED,
        )

    async def _get_execution_session(self, session_id: str) -> RuntimeSession:
        session = await self._control.service.get_session(session_id)
        self._validate_static_execution_binding(session)
        validate_workflow_proof_producers(session.workflow_blueprint, self._verifier_runner)
        return session

    def _validate_static_execution_binding(self, session: RuntimeSession) -> None:
        current_profile = self._effective_execution_profile
        if current_profile is None:
            return
        if workflow_blueprint_digest(session.workflow_blueprint) != session.workflow_digest:
            raise StaticExecutionBindingError(
                "static execution binding mismatch: persisted workflow digest is invalid"
            )
        if session.workflow_blueprint != self._workflow:
            raise StaticExecutionBindingError(
                "static execution binding mismatch: current workflow differs from admission"
            )
        admitted_profile = session.effective_execution_profile
        if admitted_profile is None:
            raise StaticExecutionBindingError(
                "static execution binding missing: no admitted effective execution profile"
            )
        if (
            admitted_profile != current_profile
            or admitted_profile.canonical_identity != current_profile.canonical_identity
        ):
            raise StaticExecutionBindingError(
                "static execution binding mismatch: current execution profile differs from admission"
            )

    def _dispatch_table(
        self,
    ) -> dict[NodeExecutionMode, NodeInvocationHandler]:
        """Type-directed node dispatch (ADR-0007): enum member -> async handler.

        Keys are EXACTLY the :class:`NodeExecutionMode` members; a lock-step
        contract test asserts table-keys == enum so the advertised surface, the
        enum, and the dispatch can never silently diverge. No raw
        ``execution_mode`` string comparison routes a node.
        """

        return {
            **self._node_invoker.dispatch_table(),
        }

    @staticmethod
    def declared_result_nodes(blueprint: WorkflowBlueprint) -> tuple[str, ...]:
        """A declared workflow's results are its admitted result_nodes or DAG sinks.

        This is fixed by the admitted blueprint, never by run timing.
        """

        return admitted_declared_result_nodes(blueprint)

    @staticmethod
    def session_completion_proposal(
        session: RuntimeSession,
        result_nodes: tuple[str, ...],
    ) -> SessionTransitionProposal:
        """Propose completion naming the result nodes the decider chose."""

        refs: list[CommittedNodeTransitionRef] = []
        for spec in session.workflow_blueprint.nodes:
            node = session.nodes[spec.key]
            attempt = node.latest_attempt()
            if (
                node.status is not NodeStatus.COMPLETED
                or attempt is None
                or attempt.admitted_outcome_digest is None
                or attempt.committed_gate_result is None
                or not attempt.transition_authorizations
            ):
                raise SessionCompletionRefusedError(
                    f"cannot propose session completion: node {node.key!r} "
                    "lacks committed transition evidence"
                )
            refs.append(
                CommittedNodeTransitionRef(
                    node_key=node.key,
                    execution_id=attempt.id,
                    outcome_digest=attempt.admitted_outcome_digest,
                    gate_result_id=attempt.committed_gate_result.id,
                    transition_authorization_digest=(
                        attempt.transition_authorizations[-1].digest
                    ),
                )
            )
        return SessionTransitionProposal(
            session_id=session.id,
            kind=SessionTransitionKind.COMPLETE,
            workflow_version=session.workflow_version,
            workflow_digest=session.workflow_digest,
            committed_nodes=tuple(refs),
            result_nodes=result_nodes,
        )

    async def _run_concurrent_batch(
        self,
        *,
        session_id: str,
        batch_keys: list[str],
        execution_owner: str | None,
        lease_ttl_seconds: int,
        lease_heartbeat_interval_seconds: float | None,
    ) -> RuntimeDecision:
        """Open independent ready nodes sequentially in Control, run Harness in parallel, commit in order."""

        opened: list[tuple[str, str, dict[str, Any], str, str, str | None, ExecutionEpisodeRequest]] = []
        base_session = await self._get_execution_session(session_id)
        for node_key in batch_keys:
            current_session = await self._get_execution_session(session_id)
            spec = current_session.workflow_blueprint.node_spec(node_key)
            mode = resolve_node_execution_mode(spec.config)
            trace_id = new_trace_id(session_id, node_key)
            owner = execution_owner or f"local:{uuid.uuid4().hex}"
            try:
                prepared_request = await self._node_invoker.prepare_request(
                    session=current_session, node_key=node_key, trace_id=trace_id,
                )
                execution = await self._control.open_node_execution(
                    session_id,
                    node_key,
                    harness_id=self._execution_harness.name,
                    lease_mode=(
                        ExecutionLeaseMode.LEASED
                        if execution_owner is not None or mode is NodeExecutionMode.SUBAGENT
                        else ExecutionLeaseMode.NO_LEASE
                    ),
                    trace_id=trace_id,
                    request_payload=(
                        execution_request_payload(prepared_request)
                        if mode is NodeExecutionMode.SUBAGENT
                        else None
                    ),
                    lease_owner=owner if mode is NodeExecutionMode.SUBAGENT else None,
                    lease_ttl_seconds=lease_ttl_seconds,
                )
                if execution_owner is not None and mode is not NodeExecutionMode.SUBAGENT:
                    execution = await self._control.grant_node_execution_lease(
                        session_id,
                        node_key,
                        execution.id,
                        owner=execution_owner,
                        ttl_seconds=lease_ttl_seconds,
                    )
            except ExecutionBudgetExhaustedError as exc:
                for _, _, _, prev_exec_id, _, prev_lease, _ in opened:
                    await self._control.abort_node_execution(
                        session_id,
                        prev_exec_id,
                        lease_token=prev_lease,
                        reason=f"sibling execution budget exhausted: {exc}",
                    )
                return RuntimeDecision(
                    kind=RuntimeDecisionKind.FAIL,
                    session_id=session_id,
                    node_key=node_key,
                    node_status=current_session.nodes[node_key].status,
                    error=str(exc),
                )
            except BaseException as exc:
                for _, _, _, prev_exec_id, _, prev_lease, _ in opened:
                    await self._control.abort_node_execution(
                        session_id,
                        prev_exec_id,
                        lease_token=prev_lease,
                        reason=f"sibling open interrupted: {type(exc).__name__}",
                    )
                raise
            opened.append(
                (
                    node_key,
                    spec.role,
                    spec.config,
                    execution.id,
                    trace_id,
                    execution.lease_token,
                    prepared_request,
                )
            )

        async def _run_one(
            entry: tuple[
                str, str, dict[str, Any], str, str, str | None, ExecutionEpisodeRequest
            ],
        ) -> ExecutionEpisodeOutcome:
            n_key, a_role, n_cfg, exec_id, tr_id, l_tok, prep_req = entry
            return await self._execution.invoke_with_lease_heartbeat(
                partial(
                    self._invoke_for_node,
                    session=base_session,
                    node_key=n_key,
                    agent_role=a_role,
                    node_config=n_cfg,
                    execution_id=exec_id,
                    trace_id=tr_id,
                    lease_token=l_tok,
                    prepared_request=prep_req,
                ),
                session_id=session_id,
                execution_id=exec_id,
                lease_token=l_tok,
                lease_ttl_seconds=lease_ttl_seconds,
                lease_heartbeat_interval_seconds=lease_heartbeat_interval_seconds,
            )

        results = await asyncio.gather(
            *(_run_one(entry) for entry in opened),
            return_exceptions=True,
        )

        first_exc: BaseException | None = None
        for entry, result in zip(opened, results, strict=True):
            n_key, _, _, exec_id, tr_id, l_tok, _ = entry
            if isinstance(result, BaseException):
                if first_exc is None:
                    first_exc = result
                await self._execution.emit_trace(
                    ObservationEventKind.NODE_EXECUTION_FAILED,
                    session_id=session_id,
                    node_key=n_key,
                    execution_id=exec_id,
                    trace_id=tr_id,
                    level="error",
                    detail={
                        "error": str(result),
                        "error_type": type(result).__name__,
                        "disposition": "interrupted",
                    },
                )
                await self._control.abort_node_execution(
                    session_id,
                    exec_id,
                    lease_token=l_tok,
                    reason=f"{type(result).__name__}: {result}",
                )
        if first_exc is not None:
            for entry, result in zip(opened, results, strict=True):
                if not isinstance(result, BaseException):
                    _, _, _, exec_id, _, l_tok, _ = entry
                    await self._control.abort_node_execution(
                        session_id,
                        exec_id,
                        lease_token=l_tok,
                        reason=f"sibling execution interrupted: {type(first_exc).__name__}",
                    )
            raise first_exc

        last_decision: RuntimeDecision | None = None
        halting_decision: RuntimeDecision | None = None
        for entry, result in zip(opened, results, strict=True):
            assert not isinstance(result, BaseException)
            _, _, _, exec_id, _, l_tok, _ = entry
            if halting_decision is None:
                decision = await self._control.consume_execution_outcome(session_id, result)
                await self._execution.emit_committed_agent_result(session_id, exec_id)
                last_decision = decision
                if decision.kind is not RuntimeDecisionKind.CONTINUE:
                    halting_decision = decision
            else:
                # Session halted (AWAIT_GATE or FAIL): preserve SUBAGENT receipt
                # on non-terminal pause (clearing its lease) or cleanly abort
                # uncommitted attempts and mark dispatched effects UNKNOWN.
                await self._control.abort_node_execution(
                    session_id,
                    exec_id,
                    lease_token=l_tok,
                    reason=f"sibling node halted session ({halting_decision.kind.value})",
                )

        if halting_decision is not None:
            return halting_decision
        if last_decision is None:
            raise RuntimeError("concurrent batch completed without a Control decision")
        return last_decision

    async def _invoke_and_commit(
        self, *, session: RuntimeSession, node_key: str, agent_role: str,
        node_config: dict[str, Any], execution_id: str, trace_id: str,
        lease_token: str | None, prepared_request: ExecutionEpisodeRequest,
    ) -> RuntimeDecision:
        outcome = await self._invoke_for_node(
            session=session, node_key=node_key, agent_role=agent_role,
            node_config=node_config, execution_id=execution_id, trace_id=trace_id,
            lease_token=lease_token, prepared_request=prepared_request,
        )
        decision = await self._control.consume_execution_outcome(session.id, outcome)
        await self._execution.emit_committed_agent_result(session.id, execution_id)
        return decision

    async def _invoke_for_node(
        self,
        *,
        session: RuntimeSession,
        node_key: str,
        agent_role: str,
        node_config: dict[str, Any],
        execution_id: str,
        trace_id: str,
        lease_token: str | None = None,
        prepared_request: ExecutionEpisodeRequest | None = None,
    ) -> ExecutionEpisodeOutcome:
        await self._execution.emit_trace(
            ObservationEventKind.EXECUTION_HARNESS_SELECTED,
            session_id=session.id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            detail={"harness_id": self._execution_harness.name},
        )
        return await self._node_invoker.invoke(
            session=session, node_key=node_key, agent_role=agent_role,
            node_config=node_config, execution_id=execution_id, trace_id=trace_id,
            harness=self._execution_harness, lease_token=lease_token,
            prepared_request=prepared_request,
        )


def _resolve_budget_arg(
    name: str,
    *,
    explicit: int | None,
    admitted: int | None,
    has_profile: bool,
    default: int,
    minimum: int = 0,
) -> int:
    if explicit is not None:
        if isinstance(explicit, bool):
            raise ValueError(f"{name} must be an integer")
        if explicit < minimum:
            raise ValueError(f"{name} must be >= {minimum}")
    if has_profile:
        if explicit is not None and explicit != admitted:
            raise ValueError(f"effective profile does not match {name}")
        return default if admitted is None else admitted
    return default if explicit is None else explicit


def _decision_budget_near(session: RuntimeSession) -> bool:
    remaining = session.decision_rounds_remaining
    profile = session.effective_execution_profile
    threshold = profile.decision_rounds_threshold if profile is not None else None
    return remaining is not None and threshold is not None and remaining <= threshold
