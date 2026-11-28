"""Shared Harness execution and Orchestration node-binding contract tests.

Raw Agent results stay separate from typed node reports, verifier evidence and
Control proposals. Real node paths preserve those bindings without granting the
Harness durable authority.
"""

from __future__ import annotations

import pytest

import hydramind.orchestration as orchestration_api
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    AttemptStatus,
    ControlPlane,
    ExecutionLeaseMode,
    InMemorySessionStore,
    NodeStatus,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    VerifierProofStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    ExecutionEpisodeResult,
    FailureCategory,
    ModelInvocationEvidence,
    ProposedStateTransition,
    ProposedTransitionKind,
    RecoverySignal,
    ToolCallEvidence,
    ToolPermissionViolation,
)
from hydramind.control.models import VerifierResult
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness.base import InvocationResult, StopReason, ToolCall
from hydramind.mas import AgentSpec
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.agent import ExecutionHarnessDependencies
from hydramind.orchestration.execution_harness import (
    ContextCompactionRequest,
    ExecutionEpisodeRequest,
    ExecutionHarness,
    ExecutionHarnessCapabilities,
    ExecutionHarnessCapabilityError,
    ExecutionHarnessFeature,
    ExecutionHarnessRuntime,
    HydraMindExecutionHarness,
    ProviderExecutionHarnessRuntime,
    SubagentSpawnRequest,
)
from hydramind.orchestration.subagent_spawn import SubagentSpawner
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolContext, ToolExecutionResult, ToolRegistry


def _linear_blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="linear",
        nodes=(
            WorkflowNodeSpec(
                key="plan", role="planner", gate_policy=BUILTIN_NO_GATE_POLICY
            ),
            WorkflowNodeSpec(
                key="write",
                role="writer",
                requires=("plan",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _no_gate_control(service: SessionService) -> ControlPlane:
    return ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )


def _wire(harness: MockProvider) -> tuple[OrchestratorAgent, SessionService]:
    service = SessionService(InMemorySessionStore())
    plane = _no_gate_control(service)
    agent = OrchestratorAgent(
        provider=harness,
        control=plane,
        workflow=_linear_blueprint(),
    )
    return agent, service


class _PassingVerifier:
    async def verify(
        self,
        *,
        session: RuntimeSession,
        node_config: dict[str, object],
        report: AgentReport,
    ) -> AgentReport:
        del node_config
        return report.model_copy(
            update={
                "verifier_results": (
                    _verifier_result(VerifierProofStatus.PROVEN, session, report),
                )
            }
        )


class _FailingVerifier:
    async def verify(
        self,
        *,
        session: RuntimeSession,
        node_config: dict[str, object],
        report: AgentReport,
    ) -> AgentReport:
        del node_config
        return report.model_copy(
            update={
                "verifier_results": (
                    _verifier_result(VerifierProofStatus.FAILED, session, report),
                )
            }
        )


class _SingleShotHarness:
    name = "single-shot"

    async def run_episode(
        self, request: ExecutionEpisodeRequest
    ) -> ExecutionEpisodeResult:
        del request
        return ExecutionEpisodeResult(
            invocation=InvocationResult(
                provider_id="single-shot-test", content="single shot",
                model_id="single-shot-model",
                stop_reason=StopReason.END_TURN,
            ),
            harness_id=self.name,
        )


class _ExplodingHarness:
    name = "exploding-harness"

    async def run_episode(
        self, request: ExecutionEpisodeRequest
    ) -> ExecutionEpisodeResult:
        del request
        raise RuntimeError("harness exploded")


def _exploding_factory(_deps: ExecutionHarnessDependencies) -> _ExplodingHarness:
    return _ExplodingHarness()


def test_request_and_outcome_are_frozen() -> None:
    assert ExecutionEpisodeRequest.model_config.get("frozen") is True
    assert ExecutionEpisodeResult.model_config.get("frozen") is True
    assert ExecutionEpisodeOutcome.model_config.get("frozen") is True


def test_outcome_load_bearing_fields_are_typed() -> None:
    """No ``Any``-typed load-bearing output field on the (broad) outcome contract."""

    fields = ExecutionEpisodeOutcome.model_fields
    assert set(fields) == {
        "session_id",
        "node_key",
        "execution_id",
        "trace_id",
        "harness_id",
        "lease_token",
        "report",
        "failure",
        "final_result",
        "model_invocations",
        "tool_evidence",
        "tool_permission_violations",
        "verifier_evidence",
        "trace_event_refs",
        "proposed_transitions",
        "recovery_signals",
        "source_receipt_digest",
    }
    assert fields["report"].annotation is AgentReport
    assert fields["failure"].annotation is FailureCategory
    # Broad outputs are concretely typed (no Any / untyped dict for load-bearing).
    assert fields["final_result"].annotation == (str | None)
    assert fields["model_invocations"].annotation == tuple[ModelInvocationEvidence, ...]
    assert fields["tool_evidence"].annotation == tuple[ToolCallEvidence, ...]
    assert fields["tool_permission_violations"].annotation == tuple[ToolPermissionViolation, ...]
    assert fields["verifier_evidence"].annotation == tuple[VerifierResult, ...]
    assert fields["trace_event_refs"].annotation == tuple[str, ...]
    assert (
        fields["proposed_transitions"].annotation
        == tuple[ProposedStateTransition, ...]
    )
    assert fields["recovery_signals"].annotation == tuple[RecoverySignal, ...]


def test_request_has_no_empty_policy_surface() -> None:
    assert "policy" not in ExecutionEpisodeRequest.model_fields


def test_harness_satisfies_protocol() -> None:
    agent, _ = _wire(MockProvider())
    assert isinstance(agent._execution_harness, ExecutionHarness)
    assert isinstance(
        HydraMindExecutionHarness(provider=MockProvider()),
        ExecutionHarness,
    )


def test_provider_runtime_exposes_harness_owned_capabilities() -> None:
    runtime = ProviderExecutionHarnessRuntime(MockProvider())

    assert isinstance(runtime, ExecutionHarnessRuntime)
    assert isinstance(runtime.capabilities, ExecutionHarnessCapabilities)
    assert runtime.capabilities.supports(
        ExecutionHarnessFeature.MULTI_TURN,
        ExecutionHarnessFeature.SUBAGENTS,
        ExecutionHarnessFeature.TEAM_INTERACTION,
        ExecutionHarnessFeature.TOOL_LOOP_STRATEGY,
        ExecutionHarnessFeature.OBSERVABILITY_EMISSION,
        ExecutionHarnessFeature.VERIFIER_INTEGRATION,
        ExecutionHarnessFeature.RECOVERY_STRATEGY,
        ExecutionHarnessFeature.BUDGET_POLICY,
    )
    assert runtime.capabilities.supports(ExecutionHarnessFeature.COMPACTION)
    runtime.capabilities.require(
        ExecutionHarnessFeature.COMPACTION,
        operation="p3-compaction",
    )
    disabled = ProviderExecutionHarnessRuntime(MockProvider(), enable_compaction=False)
    assert not disabled.capabilities.supports(ExecutionHarnessFeature.COMPACTION)
    runtime.capabilities.require(
        ExecutionHarnessFeature.SUBAGENTS,
        operation="n2-contract",
    )


@pytest.mark.asyncio
async def test_orchestration_spawner_instantiates_subagent_from_harness_capabilities() -> None:
    # ADR-0012: the harness DECLARES the capability policy; ORCHESTRATION owns the
    # spawn act. The spawner consults the harness capability declaration and
    # instantiates the sub-agent; the harness surface no longer spawns.
    runtime = ProviderExecutionHarnessRuntime(MockProvider())
    spawner = SubagentSpawner.from_runtime(runtime)
    request = SubagentSpawnRequest(
        role="researcher",
        instructions="Find references.",
    )
    subagent = await spawner.spawn(
        request,
        child_id="child-1",
        harness_name=HydraMindExecutionHarness.name,
    )

    assert subagent.id == "child-1"
    assert subagent.request == request


@pytest.mark.asyncio
async def test_harness_runtime_surface_exposes_no_spawn() -> None:
    # The narrow harness data plane never spawns (ADR-0012 §3 invariant 2).
    runtime = ProviderExecutionHarnessRuntime(MockProvider())
    assert not hasattr(runtime, "spawn_subagent")
    assert not hasattr(ExecutionHarnessRuntime, "spawn_subagent")


@pytest.mark.asyncio
async def test_runtime_compaction_fails_through_harness_capability_surface() -> None:
    runtime = ProviderExecutionHarnessRuntime(MockProvider(), enable_compaction=False)

    with pytest.raises(ExecutionHarnessCapabilityError, match="compaction"):
        await runtime.compact_context(ContextCompactionRequest(session_id="sess-1"))


def test_execution_helpers_are_not_public_api() -> None:
    for name in (
        "ExecutionHarness",
        "HydraMindExecutionHarness",
        "ExecutionEpisodeRequest",
        "ExecutionEpisodeOutcome",
        "FailureCategory",
    ):
        assert name not in orchestration_api.__all__


@pytest.mark.asyncio
async def test_node_adapter_wraps_report_and_does_not_mutate_session() -> None:
    backend = MockProvider(scripted=[ScriptedTurn(content='{"outline": "ok"}')])
    agent, service = _wire(backend)
    session = await agent.start_session(input_payload={"topic": "x"}, orchestration=SessionOrchestration.DECLARED)
    parent = await agent._control.open_node_execution(
        session.id,
        "plan",
        harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-adapter-report",
    )
    assert parent.trace_id is not None
    session = await service.get_session(session.id)

    before = session.model_dump()
    outcome = await agent._invoke_for_node(
        session=session,
        node_key="plan",
        agent_role="planner",
        node_config={},
        execution_id=parent.id,
        trace_id=parent.trace_id,
    )

    assert isinstance(outcome, ExecutionEpisodeOutcome)
    assert isinstance(outcome.report, AgentReport)
    assert outcome.report.node_key == "plan"
    assert outcome.failure is FailureCategory.NONE
    # Orchestration proposes; Control owns transitions -> session unchanged.
    assert session.model_dump() == before


@pytest.mark.asyncio
async def test_s3_red_orchestrator_preserves_complete_episode_outcome() -> None:
    """WP0 RED: orchestration must not project an episode down to AgentReport."""

    service = SessionService(InMemorySessionStore())
    control = _no_gate_control(service)
    agent = OrchestratorAgent(
        provider=MockProvider(),
        control=control,
        workflow=WorkflowBlueprint(
            name="s3-outcome-preservation",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="worker",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
        execution_harness_factory=lambda _deps: _SingleShotHarness(),
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    parent = await control.open_node_execution(
        session.id,
        "work",
        harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-s3-red",
    )
    assert parent.trace_id is not None
    session = await service.get_session(session.id)

    candidate = await agent._invoke_for_node(
        session=session,
        node_key="work",
        agent_role="worker",
        node_config={},
        execution_id=parent.id,
        trace_id=parent.trace_id,
    )

    assert isinstance(candidate, ExecutionEpisodeOutcome)
    assert candidate.final_result == "single shot"


def _verifier_result(
    status: VerifierProofStatus, session: RuntimeSession, report: AgentReport,
) -> VerifierResult:
    return VerifierResult(
        session_id=session.id,
        node_key=report.node_key,
        execution_id=report.execution_id,
        trace_id=report.trace_id,
        evaluator_ref="execution.conformance",
        evaluator_profile_ref="test.execution-conformance",
        evaluator_profile_version="1",
        evaluator_profile_digest="sha256:" + "1" * 64,
        task_contract_ref="workflow://test/task-contract",
        task_contract_digest="sha256:" + "2" * 64,
        proof_status=status,
    )


@pytest.mark.asyncio
async def test_node_adapter_populates_broad_typed_outputs_additively() -> None:
    """Node binding preserves typed outputs without mutating RuntimeSession."""

    backend = MockProvider(scripted=[ScriptedTurn(content='{"text": "draft body"}')])
    agent, service = _wire(backend)
    session = await agent.start_session(input_payload={"topic": "x"}, orchestration=SessionOrchestration.DECLARED)
    parent = await agent._control.open_node_execution(
        session.id,
        "plan",
        harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-adapter-typed-outputs",
    )
    assert parent.trace_id is not None
    session = await service.get_session(session.id)

    before = session.model_dump()
    outcome = await agent._invoke_for_node(
        session=session,
        node_key="plan",
        agent_role="planner",
        node_config={},
        execution_id=parent.id,
        trace_id=parent.trace_id,
    )

    # Typed broad outputs derived from already-available report data.
    assert outcome.failure is FailureCategory.NONE
    assert outcome.final_result == "draft body"
    assert isinstance(outcome.verifier_evidence, tuple)
    assert all(isinstance(v, VerifierResult) for v in outcome.verifier_evidence)
    assert outcome.proposed_transitions == (
        ProposedStateTransition(
            node_key="plan", kind=ProposedTransitionKind.COMPLETE, reason=""
        ),
    )
    # Success episode emits no recovery signal.
    assert outcome.recovery_signals == ()
    assert outcome.proposed_transitions[0].kind.value == "complete"
    # Orchestration proposes; Control owns transitions -> session unchanged.
    assert session.model_dump() == before


@pytest.mark.asyncio
async def test_default_harness_multi_round_tools_and_final_answer() -> None:
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                content="plan: call first tool",
                tool_calls=(
                    ToolCall(
                        id="call-1",
                        name="test.echo",
                        arguments={"value": "first"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(
                content="observe first; call second tool",
                tool_calls=(
                    ToolCall(
                        id="call-2",
                        name="test.echo",
                        arguments={"value": "second"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content="final answer"),
        ]
    )

    async def echo(args, context):
        del context
        return ToolExecutionResult.ok({"echo": args["value"]})

    tools = ToolRegistry(default_context=ToolContext(dry_run=False))
    tools.register_function(
        name="test.echo",
        description="echo",
        input_schema={"type": "object", "additionalProperties": True},
        handler=echo,
    )
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=WorkflowBlueprint(
            name="multi-round-flow",
            nodes=(WorkflowNodeSpec(key="work", role="worker"),),
        ),
        tool_provider=tools,
        tool_runner=tools,
        verifier_runner=_PassingVerifier(),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    execution = await control.open_node_execution(
        session.id,
        "work",
        harness_id=HydraMindExecutionHarness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-multi-round",
    )
    snapshot = await service.get_session(session.id)

    outcome = await agent._invoke_for_node(
        session=snapshot,
        node_key="work",
        agent_role="worker",
        node_config={},
        execution_id=execution.id,
        trace_id="trace-multi-round",
    )

    assert outcome.report.harness_id == HydraMindExecutionHarness.name
    assert outcome.failure is FailureCategory.NONE
    assert outcome.final_result == "final answer"
    assert [item.round_no for item in outcome.model_invocations] == [0, 1, 2]
    assert [item.round_no for item in outcome.tool_evidence] == [1, 2]
    assert [item.tool_name for item in outcome.tool_evidence] == ["test.echo", "test.echo"]
    assert all(item.effect_request_id for item in outcome.tool_evidence)
    assert outcome.verifier_evidence
    assert outcome.proposed_transitions[0].kind is ProposedTransitionKind.COMPLETE
    stored = await service.get_session(session.id)
    ledger = stored.nodes["work"].attempts[-1].tool_executions
    assert [item.tool_call_id for item in ledger] == ["call-1", "call-2"]


@pytest.mark.asyncio
async def test_default_harness_threads_verifier_failure_as_evidence_not_failure() -> None:
    provider = MockProvider(scripted=[ScriptedTurn(content="bad")])
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=WorkflowBlueprint(
            name="default-fail-flow",
            nodes=(WorkflowNodeSpec(key="work", role="worker"),),
        ),
        verifier_runner=_FailingVerifier(),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    execution = await control.open_node_execution(
        session.id,
        "work",
        harness_id=HydraMindExecutionHarness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-default-fail",
    )
    snapshot = await service.get_session(session.id)

    outcome = await agent._invoke_for_node(
        session=snapshot,
        node_key="work",
        agent_role="worker",
        node_config={},
        execution_id=execution.id,
        trace_id="trace-default-fail",
    )

    assert outcome.report.harness_id == HydraMindExecutionHarness.name
    # ADR-0015 D1/D2: failed verifier proof is a delivery fact for the Gate,
    # not an episode failure; the node still proposes COMPLETE.
    assert outcome.failure is FailureCategory.NONE
    assert (
        outcome.verifier_evidence[0].proof_status
        is VerifierProofStatus.FAILED
    )
    assert outcome.proposed_transitions[0].kind is ProposedTransitionKind.COMPLETE
    assert outcome.recovery_signals == ()


@pytest.mark.asyncio
async def test_default_subagent_mode_threads_verifier_failure_as_evidence_not_failure() -> None:
    from hydramind.orchestration.agent_invocation import execution_request_payload

    node_config = {
        "execution_mode": "subagent",
        "mas_agent": AgentSpec(id="writer", role="writer").model_dump(mode="json"),
    }
    provider = MockProvider(scripted=[ScriptedTurn(content="writer done")])
    service = SessionService(InMemorySessionStore())
    control = _no_gate_control(service)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=WorkflowBlueprint(
            name="default-subagent-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="write",
                    role="writer",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config=node_config,
                ),
            ),
        ),
        verifier_runner=_FailingVerifier(),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    prepared = await agent._node_invoker.prepare_request(
        session=session, node_key="write", trace_id="trace-default-subagent-fail"
    )
    execution = await control.open_node_execution(
        session.id,
        "write",
        harness_id=HydraMindExecutionHarness.name,
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-default-subagent-fail",
        request_payload=execution_request_payload(prepared),
        lease_owner="test-owner",
    )
    snapshot = await service.get_session(session.id)

    outcome = await agent._invoke_for_node(
        session=snapshot,
        node_key="write",
        agent_role="writer",
        node_config=node_config,
        execution_id=execution.id,
        trace_id="trace-default-subagent-fail",
        lease_token=execution.lease_token,
        prepared_request=prepared,
    )

    assert outcome.report.harness_id == HydraMindExecutionHarness.name
    # ADR-0015 D1/D2: failed verifier proof is a delivery fact for the Gate,
    # not an episode failure; the node still proposes COMPLETE.
    assert outcome.failure is FailureCategory.NONE
    assert (
        outcome.verifier_evidence[0].proof_status
        is VerifierProofStatus.FAILED
    )
    assert outcome.proposed_transitions[0].kind is ProposedTransitionKind.COMPLETE
    assert outcome.recovery_signals == ()


@pytest.mark.asyncio
async def test_default_harness_emits_the_admission_envelope_contract() -> None:
    harness_id = HydraMindExecutionHarness.name
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                content="call tool",
                tool_calls=(
                    ToolCall(
                        id="call-envelope",
                        name="test.echo",
                        arguments={"value": "evidence"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content="final answer"),
        ]
    )

    async def echo(args, context):
        del context
        return ToolExecutionResult.ok({"echo": args["value"]})

    tools = ToolRegistry(default_context=ToolContext(dry_run=False))
    tools.register_function(
        name="test.echo",
        description="echo",
        input_schema={"type": "object", "additionalProperties": True},
        handler=echo,
    )
    service = SessionService(InMemorySessionStore())
    control = _no_gate_control(service)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=WorkflowBlueprint(
            name="harness-envelope",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="worker",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
        tool_provider=tools,
        tool_runner=tools,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    assert decision.kind is RuntimeDecisionKind.COMPLETE

    stored = await service.get_session(session.id)
    attempt = stored.nodes["work"].latest_attempt()
    assert attempt is not None
    assert attempt.harness_id == harness_id
    assert attempt.admitted_outcome is not None
    outcome = attempt.admitted_outcome
    assert outcome.harness_id == harness_id
    assert outcome.report.harness_id == harness_id
    assert outcome.execution_id == attempt.id
    assert len(outcome.model_invocations) == 2
    assert len(outcome.tool_evidence) == 1
    effect_request_id = outcome.tool_evidence[0].effect_request_id
    assert effect_request_id is not None
    assert effect_request_id in stored.effect_requests


@pytest.mark.asyncio
async def test_default_harness_admits_all_subagent_dag_tool_evidence() -> None:
    harness_id = HydraMindExecutionHarness.name
    research_final = "research done"
    writer_final = "writer done"
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                content="research tool",
                tool_calls=(
                    ToolCall(
                        id="provider-reused-id",
                        name="test.echo",
                        arguments={"value": "research"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content=research_final),
            ScriptedTurn(
                content="writer tool",
                tool_calls=(
                    ToolCall(
                        id="provider-reused-id",
                        name="test.echo",
                        arguments={"value": "writer"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content=writer_final),
        ]
    )

    async def echo(args, context):
        del context
        return ToolExecutionResult.ok({"echo": args["value"]})

    tools = ToolRegistry(default_context=ToolContext(dry_run=False))
    tools.register_function(
        name="test.echo",
        description="echo",
        input_schema={"type": "object", "additionalProperties": True},
        handler=echo,
    )
    service = SessionService(InMemorySessionStore())
    control = _no_gate_control(service)
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=WorkflowBlueprint(
            name="subagent-dag-tool-envelope",
            nodes=(
                WorkflowNodeSpec(
                    key="researcher",
                    role="researcher",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config={"execution_mode": "subagent", "tools": ["test.echo"]},
                ),
                WorkflowNodeSpec(
                    key="writer",
                    role="writer",
                    requires=("researcher",),
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config={"execution_mode": "subagent", "tools": ["test.echo"]},
                ),
            ),
        ),
        tool_provider=tools,
        tool_runner=tools,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    assert decision.kind is RuntimeDecisionKind.COMPLETE

    stored = await service.get_session(session.id)
    attempts = [stored.nodes[key].latest_attempt() for key in ("researcher", "writer")]
    assert all(attempt is not None and attempt.harness_id == harness_id for attempt in attempts)
    outcomes = tuple(attempt.admitted_outcome for attempt in attempts if attempt is not None)
    assert all(item is not None for item in outcomes)
    assert sum(len(item.model_invocations) for item in outcomes if item) == 4
    tool_evidence = tuple(
        evidence
        for item in outcomes
        if item is not None
        for evidence in item.tool_evidence
    )
    assert [item.tool_call_id for item in tool_evidence] == [
        "provider-reused-id",
        "provider-reused-id",
    ]
    request_ids = [item.effect_request_id for item in tool_evidence]
    assert all(item is not None for item in request_ids)
    assert len(set(request_ids)) == 2
    assert set(request_ids) == set(stored.effect_requests)


@pytest.mark.asyncio
async def test_harness_exception_is_not_admitted_as_an_episode_outcome() -> None:
    # ADR-0015 D6: the orchestrator no longer catches a Harness exception into
    # an UNKNOWN/FAIL outcome; it aborts the execution and re-raises.
    service = SessionService(InMemorySessionStore())
    control = _no_gate_control(service)
    agent = OrchestratorAgent(
        provider=MockProvider(),
        control=control,
        workflow=WorkflowBlueprint(
            name="exception-envelope",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="worker",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
        execution_harness_factory=_exploding_factory,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError, match="harness exploded"):
        await agent.run_session(session.id)

    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.RUNNING
    assert stored.nodes["work"].status is NodeStatus.QUEUED
    attempt = stored.nodes["work"].latest_attempt()
    assert attempt is not None
    assert attempt.status is AttemptStatus.ABORTED
    assert attempt.error == "RuntimeError: harness exploded"
    assert attempt.admitted_outcome is None
    assert attempt.committed_gate_result is None


@pytest.mark.asyncio
async def test_orchestrator_runs_full_session_through_harness_path() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"outline": "intro,body"}'),
            ScriptedTurn(content='{"text": "full draft"}'),
        ]
    )
    agent, service = _wire(backend)
    session = await agent.start_session(input_payload={"topic": "x"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED
    assert s.nodes["plan"].status is NodeStatus.COMPLETED
    assert s.nodes["write"].status is NodeStatus.COMPLETED
