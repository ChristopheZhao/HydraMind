"""OrchestratorAgent end-to-end with MockProvider (no live LLM)."""

from __future__ import annotations

import json

import pytest

import hydramind.orchestration as orchestration_api
import hydramind.orchestration.agent as agent_module
import hydramind.orchestration.agent_invocation as agent_invocation_module
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    AttemptStatus,
    ControlPlane,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    GatePolicyMode,
    HumanDecision,
    InMemorySessionStore,
    InteractionLogEventKind,
    NodeGatePolicy,
    NodeResolution,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    ToolExecutionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.gating import GateContract, GateRegistry
from hydramind.harness.base import StopReason, ToolCall, ToolSpec
from hydramind.mas import AgentSpec, CollaborationProtocol, SharedWorkspace, TeamSpec
from hydramind.memory import InMemoryMemoryStore, MemoryScope
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    MemoryContextPolicy,
    MemoryContextQuery,
    NodeExecutionMode,
    OrchestratorAgent,
    PlanTaskSpec,
    PromptLibrary,
    PromptTemplate,
    PromptTemplateVariableError,
    StoreMemoryContextRetriever,
    WorkflowGraph,
)
from hydramind.orchestration.agent_context import AgentPromptContextBuilder
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.agent_tools import AgentToolExecutor
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import (
    ToolContext,
    ToolExecutionResult,
    ToolPolicy,
    ToolRegistry,
    ToolRiskClass,
    build_default_tool_registry,
)
from tests.gate_facts import FixedFactEvaluator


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


def _default_gate_fn():
    return GateRegistry(
        (),
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()


def _control(service: SessionService) -> ControlPlane:
    return ControlPlane(service, gate_fn=_default_gate_fn())


async def _complete_node_via_control(
    plane: ControlPlane,
    session_id: str,
    node_key: str,
    output: dict[str, object],
) -> None:
    trace_id = f"trace-manual-{node_key}"
    execution = await plane.open_node_execution(
        session_id,
        node_key,
        harness_id="test-manual-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id=trace_id,
    )
    report = AgentReport(
        node_key=node_key,
        agent_id=(await plane.service.get_session(session_id)).workflow_blueprint.node_spec(node_key).role,
        harness_id="test-manual-harness",
        execution_id=execution.id,
        trace_id=trace_id,
        output=output,
    )
    await plane.consume_execution_outcome(
        session_id,
        ExecutionEpisodeOutcome(
            session_id=session_id,
            node_key=node_key,
            execution_id=execution.id,
            trace_id=trace_id,
            harness_id="test-manual-harness",
            report=report,
            final_result=json.dumps(output, sort_keys=True),
            proposed_transitions=(
                ProposedStateTransition(
                    node_key=node_key,
                    kind=ProposedTransitionKind.COMPLETE,
                ),
            ),
        ),
    )


def _wire(
    *,
    provider: MockProvider | None = None,
    gate_fn=None,
    prompts: PromptLibrary | None = None,
    memory_retriever=None,
) -> tuple[OrchestratorAgent, SessionService]:
    store = InMemorySessionStore()
    service = SessionService(store)
    plane = ControlPlane(service, gate_fn=gate_fn or _default_gate_fn())
    agent = OrchestratorAgent(
        provider=provider or MockProvider(),
        control=plane,
        workflow=_linear_blueprint(),
        prompts=prompts,
        memory_retriever=memory_retriever,
    )
    return agent, service


def test_agent_tool_loop_boundary_is_internal() -> None:
    assert not hasattr(OrchestratorAgent, "_drain_tool_calls")
    assert not hasattr(OrchestratorAgent, "_execute_tool_round")
    assert not hasattr(OrchestratorAgent, "_run_tool_calls")
    assert not hasattr(OrchestratorAgent, "_tool_context_for")
    assert not hasattr(OrchestratorAgent, "_tool_execution_metadata")
    assert not hasattr(OrchestratorAgent, "_tool_result_metadata")

    assert not hasattr(AgentToolExecutor, "drain_tool_calls")
    assert hasattr(AgentToolExecutor, "execute_tool_round")
    assert "AgentToolExecutor" not in orchestration_api.__all__


def test_agent_prompt_context_boundary_is_internal() -> None:
    assert not hasattr(OrchestratorAgent, "_compose_messages")
    assert not hasattr(OrchestratorAgent, "_memory_context_for_node")
    assert not hasattr(agent_module, "_session_memory_context_policy")
    assert not hasattr(agent_module, "_upstream_context")
    assert not hasattr(agent_module, "_execution_context")

    assert hasattr(AgentPromptContextBuilder, "compose_messages")
    assert "AgentPromptContextBuilder" not in orchestration_api.__all__


@pytest.mark.asyncio
async def test_configured_prompt_missing_variable_raises_without_default_fallback() -> None:
    service = SessionService(InMemorySessionStore())
    blueprint = WorkflowBlueprint(
        name="prompted",
        nodes=(WorkflowNodeSpec(key="work", role="writer"),),
    )
    session = await service.create_session(blueprint, orchestration=SessionOrchestration.DECLARED)
    prompts = PromptLibrary(
        {"writer": PromptTemplate(role="writer", system="s", user_template="{topic}")}
    )
    builder = AgentPromptContextBuilder(workflow=blueprint, prompts=prompts)

    with pytest.raises(
        PromptTemplateVariableError, match="'writer' references missing variable 'topic'"
    ):
        await builder.compose_messages(session, "work", "writer")

    system, _ = await builder.compose_messages(session, "work", "reviewer")
    assert "reviewer" in system


def test_agent_execution_support_boundary_is_internal() -> None:
    assert not hasattr(OrchestratorAgent, "_invoke_for_node_with_lease_heartbeat")
    assert not hasattr(OrchestratorAgent, "_heartbeat_execution_lease_until_stopped")
    assert not hasattr(OrchestratorAgent, "_invoke_subagent")
    assert not hasattr(OrchestratorAgent, "_invoke_model")
    assert not hasattr(OrchestratorAgent, "_emit_trace")
    assert not hasattr(agent_module, "_new_trace_id")
    assert not hasattr(agent_module, "_lease_heartbeat_interval_seconds")

    assert hasattr(AgentExecutionRuntime, "invoke_with_lease_heartbeat")
    assert not hasattr(AgentExecutionRuntime, "invoke_model")
    assert hasattr(AgentExecutionRuntime, "invoke_subagent")
    assert "AgentExecutionRuntime" not in orchestration_api.__all__


def test_agent_node_invocation_boundary_is_internal() -> None:
    assert not hasattr(OrchestratorAgent, "_dispatch_direct")
    assert not hasattr(OrchestratorAgent, "_dispatch_subagent")
    assert not hasattr(OrchestratorAgent, "_dispatch_team")
    assert not hasattr(agent_module, "_NoToolProvider")
    assert not hasattr(agent_module, "_subagent_tool_origin")
    assert not hasattr(agent_module, "_tool_call_names")

    assert hasattr(agent_invocation_module, "AgentNodeInvoker")
    assert hasattr(agent_invocation_module, "default_report_builder")
    assert "AgentNodeInvoker" not in orchestration_api.__all__


@pytest.mark.asyncio
async def test_run_session_drives_linear_workflow_to_completion() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"outline": "intro,body,conclusion"}'),
            ScriptedTurn(content='{"text": "full draft"}'),
        ]
    )
    agent, service = _wire(provider=backend)

    session = await agent.start_session(input_payload={"topic": "abstractions"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED
    assert s.nodes["plan"].status is NodeStatus.COMPLETED
    assert s.nodes["write"].status is NodeStatus.COMPLETED
    # O7: a declared session's result is its DAG sink ("write"), fixed by the
    # admitted recipe; Control derives the summary from that node's output.
    assert s.summary_output == {"write": {"text": "full draft"}}


@pytest.mark.asyncio
async def test_orchestrator_records_completion_when_dag_exhausted() -> None:
    """The orchestrator (not control) decides completion when no node is ready.

    Drive every node to COMPLETED via control (which never auto-completes the
    session), then prove ``run_session`` detects empty-ready-while-RUNNING and
    proposes session completion through
    ``ControlPlane.consume_session_transition_proposal``.
    This pins the equivalence: ready_nodes empty while RUNNING ⟺ all remaining
    nodes terminal → orchestrator records completion.
    """
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"outline": "ok"}'),
            ScriptedTurn(content='{"text": "draft"}'),
        ]
    )
    agent, service = _wire(provider=backend)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    # Manually drive both nodes to COMPLETED through the control plane only.
    plane = agent._control
    await _complete_node_via_control(plane, session.id, "plan", {"a": 1})
    await _complete_node_via_control(plane, session.id, "write", {"b": 2})
    # Control recorded both node completions but left the session RUNNING.
    mid = await service.get_session(session.id)
    assert mid.status is SessionStatus.RUNNING
    assert all(node.status is NodeStatus.COMPLETED for node in mid.nodes.values())

    graph = WorkflowGraph(_linear_blueprint())
    assert graph.ready_nodes(mid) == []  # ready-empty ⟺ all-terminal equivalence

    # run_session now finds nothing ready and records completion (one node-free
    # loop iteration, no harness call).
    decision = await agent.run_session(session.id)
    assert decision.kind is RuntimeDecisionKind.COMPLETE
    final = await service.get_session(session.id)
    assert final.status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_run_session_returns_clean_fail_for_terminal_session_without_nodes() -> None:
    """A cancelled terminal session with no nodes returns FAIL, not a crash.

    Regression for PLAN-20260612-001 D1: the terminal-status branch in
    ``run_session`` dereferenced ``session.nodes.get("", None).status`` when
    ``session.nodes`` was empty, raising ``AttributeError`` instead of
    recording the terminal outcome.
    """
    store = InMemorySessionStore()
    service = SessionService(store)
    plane = ControlPlane(service)
    blueprint = WorkflowBlueprint(name="empty", nodes=())
    agent = OrchestratorAgent(provider=MockProvider(), control=plane, workflow=blueprint)
    session = await service.create_session(blueprint, orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)
    await service.cancel_session(session.id)

    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.FAIL
    assert decision.node_status is NodeStatus.FAILED
    assert decision.error is None


@pytest.mark.asyncio
async def test_run_session_returns_clean_complete_for_terminal_session_without_nodes() -> None:
    """A COMPLETED session with no nodes returns a COMPLETE decision (D1)."""
    service = SessionService(InMemorySessionStore())
    plane = ControlPlane(service)
    blueprint = WorkflowBlueprint(name="empty", nodes=())
    agent = OrchestratorAgent(provider=MockProvider(), control=plane, workflow=blueprint)
    session = await service.create_session(blueprint, orchestration=SessionOrchestration.DECLARED)
    await service.mark_session_running(session.id)

    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert decision.node_status is NodeStatus.COMPLETED
    assert decision.error is None


@pytest.mark.asyncio
async def test_gate_halts_run_and_resume_continues() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"outline": "ok"}'),
            ScriptedTurn(content='{"draft": "..."}'),
        ]
    )
    registry = GateRegistry(
        (
            FixedFactEvaluator(
                GateContract(ref="review", applies_to_nodes=("write",))
            ),
        ),
        profile_ref="test.review-profile",
    )
    review_policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    agent = OrchestratorAgent(
        provider=backend,
        control=control,
        workflow=WorkflowBlueprint(
            name="review-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="plan",
                    role="planner",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
                WorkflowNodeSpec(
                    key="write",
                    role="writer",
                    requires=("plan",),
                    gate_policy=review_policy,
                ),
            ),
        ),
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    halted = await agent.run_session(session.id)
    assert halted.kind is RuntimeDecisionKind.AWAIT_GATE
    assert halted.gate is not None

    s = await service.get_session(session.id)
    assert s.status is SessionStatus.WAITING_GATE

    # G2: the decision goes to Control's entry; the agent then runs on.
    await control.submit_decision(
        session.id,
        HumanDecision(
            gate_id=halted.gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=(halted.gate.name,),
            actor="reviewer",
        ),
    )
    resumed = await agent.run_session(session.id)
    assert resumed.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_default_report_builder_parses_json_content() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"k": "v", "n": 1}'),
            ScriptedTurn(content="plain text response"),
        ]
    )
    agent, service = _wire(provider=backend)

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    s = await service.get_session(session.id)
    plan_output = s.nodes["plan"].attempts[-1].output
    write_output = s.nodes["write"].attempts[-1].output
    assert plan_output == {"k": "v", "n": 1}
    assert write_output == {"text": "plain text response"}


@pytest.mark.asyncio
async def test_prompts_are_rendered_and_passed_to_harness() -> None:
    backend = MockProvider()
    prompts = PromptLibrary(
        {
            "planner": PromptTemplate(
                role="planner",
                system="You are a planner for {workflow_name}.",
                user_template="Plan node {node_key} given input {input}.",
            ),
            "writer": PromptTemplate(
                role="writer",
                system="You write.",
                user_template="{input}",
            ),
        }
    )
    agent, _service = _wire(provider=backend, prompts=prompts)
    session = await agent.start_session(input_payload={"topic": "X"}, orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    first_call = backend.invocations[0]
    assert first_call["system"] == "You are a planner for linear."
    assert first_call["role"] == "planner"
    assert (
        "Plan node 'plan'" in first_call["messages"][0].content
        or "plan" in first_call["messages"][0].content
    )


@pytest.mark.asyncio
async def test_executor_prompt_receives_opted_in_memory_context() -> None:
    store = InMemoryMemoryStore()
    await store.append(
        MemoryScope.WORKFLOW,
        "linear",
        "episode.previous",
        {"lesson": "keep drafts short"},
    )
    prompts = PromptLibrary(
        {
            "planner": PromptTemplate(
                role="planner",
                system="planner",
                user_template="{memory_context}",
            ),
            "writer": PromptTemplate(
                role="writer",
                system="writer",
                user_template="{input}",
            ),
        }
    )
    policy = MemoryContextPolicy(
        enabled=True,
        queries=(
            MemoryContextQuery(
                scope=MemoryScope.WORKFLOW,
                scope_id="linear",
                key_prefix="episode.",
                unattributed="business",
                limit=1,
            ),
        ),
    )
    backend = MockProvider()
    agent, service = _wire(
        provider=backend,
        prompts=prompts,
        memory_retriever=StoreMemoryContextRetriever(store),
    )

    session = await agent.start_session(
        input_payload={"topic": "X"},
        metadata={"memory_context": policy.model_dump(mode="json")},
        orchestration=SessionOrchestration.DECLARED,
    )
    await agent.run_session(session.id)

    payload = json.loads(backend.invocations[0]["messages"][0].content)
    assert payload["entries"][0]["value"] == {"lesson": "keep drafts short"}
    assert payload["entries"][0]["evidence_ref"].startswith("memory://workflow/linear/")
    stored = await service.get_session(session.id)
    assert "entries" not in stored.metadata["memory_context"]


@pytest.mark.asyncio
async def test_executor_prompt_requires_memory_policy_opt_in() -> None:
    store = InMemoryMemoryStore()
    await store.append(MemoryScope.GLOBAL, "global", "episode.any", {"lesson": "x"})
    prompts = PromptLibrary(
        {
            "planner": PromptTemplate(
                role="planner",
                system="planner",
                user_template="{memory_context}",
            ),
            "writer": PromptTemplate(role="writer", system="writer", user_template="{input}"),
        }
    )
    backend = MockProvider()
    agent, _service = _wire(
        provider=backend,
        prompts=prompts,
        memory_retriever=StoreMemoryContextRetriever(store),
    )

    session = await agent.start_session(input_payload={"topic": "X"}, orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    assert json.loads(backend.invocations[0]["messages"][0].content) == {}


@pytest.mark.asyncio
async def test_missing_prompt_uses_builtin_prompt_fallback() -> None:
    backend = MockProvider(scripted=[ScriptedTurn(content='{"ok": true}')])
    service = SessionService(InMemorySessionStore())
    plane = _control(service)
    agent = OrchestratorAgent(
        provider=backend,
        control=plane,
        workflow=WorkflowBlueprint(
            name="fallback",
            nodes=(WorkflowNodeSpec(key="inspect", role="reviewer"),),
        ),
    )

    session = await agent.start_session(input_payload={"topic": "X"}, orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    first_call = backend.invocations[0]
    assert first_call["system"] == "You are the reviewer for node 'inspect' in workflow 'fallback'."
    assert first_call["messages"][0].content == '{"topic": "X"}'


@pytest.mark.asyncio
async def test_unresolved_tool_calls_end_the_loop_without_failing() -> None:
    # The loop's turn limit ends this iteration: the report records the call as
    # unexecuted (no result, no effect) and the node is not failed.
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(ToolCall(id="t1", name="search", arguments={"q": "x"}),),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"final": true}'),
        ]
    )
    class SearchTools:
        def tools_for(self, node_key: str) -> list[ToolSpec]:
            return [ToolSpec(name="search", description="search", input_schema={})] if node_key == "plan" else []

    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend, control=_control(service), workflow=_linear_blueprint(),
        tool_provider=SearchTools(), max_tool_rounds=0,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED
    attempt = s.nodes["plan"].latest_attempt()
    assert attempt.status is AttemptStatus.SUCCEEDED
    admitted = attempt.admitted_outcome
    assert admitted is not None
    assert admitted.failure is FailureCategory.NONE
    assert admitted.report.error is None
    assert admitted.report.output["unexecuted_tool_calls"] == [
        {"id": "t1", "name": "search", "arguments": {"q": "x"}}
    ]
    assert admitted.tool_evidence == ()
    assert attempt.tool_executions == []
    assert s.effect_requests == {}


@pytest.mark.asyncio
async def test_tool_runner_executes_calls_and_feeds_results_back(tmp_path) -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_json",
                        arguments={"path": "node/output.json", "data": {"ok": True}},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
            ScriptedTurn(content='{"text": "writer done"}'),
        ]
    )
    tools = build_default_tool_registry(context=ToolContext(artifact_root=tmp_path, dry_run=True))
    service = SessionService(InMemorySessionStore())
    plane = _control(service)
    agent = OrchestratorAgent(
        provider=backend,
        control=plane,
        workflow=_linear_blueprint(),
        tool_provider=tools,
        tool_runner=tools,
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    assert (tmp_path / "node" / "output.json").exists()
    assert len(backend.invocations) == 3
    tool_message = backend.invocations[1]["messages"][-1]
    assert tool_message.tool_results
    s = await service.get_session(session.id)
    assert s.nodes["plan"].attempts[-1].output == {"used_tool": True}
    ledger = s.nodes["plan"].attempts[-1].tool_executions
    assert len(ledger) == 1
    assert ledger[0].tool_call_id == "tool-1"
    assert ledger[0].tool_name == "artifact.write_json"
    assert ledger[0].status is ToolExecutionStatus.SUCCEEDED
    assert ledger[0].result_preview["content_json"] is True
    assert ledger[0].content_length is not None
    assert ledger[0].metadata["risk_class"] == "write_artifact"
    assert ledger[0].metadata["side_effect_class"] == "artifact_write"
    assert ledger[0].effect_request_id in s.effect_requests
    assert ledger[0].metadata["effect_request_id"] == ledger[0].effect_request_id
    assert ledger[0].metadata["intent_digest"].startswith("sha256:")


@pytest.mark.asyncio
async def test_tool_drain_executes_identical_new_calls_with_distinct_request_ids(
    tmp_path,
) -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "node/out.txt", "content": "ok"},
                    ),
                    ToolCall(
                        id="tool-2",
                        name="artifact.write_text",
                        arguments={"path": "node/out.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
        ]
    )
    call_count = 0

    async def write_text(args, context):
        nonlocal call_count
        del context
        call_count += 1
        return ToolExecutionResult.ok({"path": args["path"], "value": call_count})

    tools = ToolRegistry(default_context=ToolContext(artifact_root=tmp_path, dry_run=False))
    tools.register_function(
        name="artifact.write_text",
        description="write text",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        handler=write_text,
        policy=ToolPolicy(risk_class=ToolRiskClass.WRITE_ARTIFACT),
    )
    observer = ListObserver()
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend,
        control=_control(service),
        workflow=WorkflowBlueprint(
            name="reuse-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="writer",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                ),
            ),
        ),
        tool_provider=tools,
        tool_runner=tools,
        emitter=Emitter([observer]),
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert call_count == 2
    tool_message = backend.invocations[1]["messages"][-1]
    assert [result.tool_call_id for result in tool_message.tool_results] == [
        "tool-1",
        "tool-2",
    ]
    assert tool_message.tool_results[0].content != tool_message.tool_results[1].content

    stored = await service.get_session(session.id)
    ledger = stored.nodes["work"].latest_attempt().tool_executions
    assert len(ledger) == 2
    first, second = ledger
    assert first.status is ToolExecutionStatus.SUCCEEDED
    assert second.status is ToolExecutionStatus.SUCCEEDED
    assert "reused_result" not in first.metadata
    assert "reused_result" not in second.metadata
    assert first.effect_request_id != second.effect_request_id
    assert first.metadata["intent_digest"] == second.metadata["intent_digest"]

    completed = [
        event for event in observer.events if event.kind is ObservationEventKind.TOOL_CALL_COMPLETED
    ]
    assert all("reused_result" not in event.detail["execution_metadata"] for event in completed)


@pytest.mark.asyncio
async def test_tool_drain_keeps_distinct_intents_separate(tmp_path) -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "node/a.txt", "content": "one"},
                    ),
                    ToolCall(
                        id="tool-2",
                        name="artifact.write_text",
                        arguments={"path": "node/b.txt", "content": "two"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
        ]
    )
    seen_paths: list[str] = []

    async def write_text(args, context):
        del context
        seen_paths.append(str(args["path"]))
        return ToolExecutionResult.ok({"path": args["path"], "count": len(seen_paths)})

    tools = ToolRegistry(default_context=ToolContext(artifact_root=tmp_path, dry_run=False))
    tools.register_function(
        name="artifact.write_text",
        description="write text",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        handler=write_text,
        policy=ToolPolicy(risk_class=ToolRiskClass.WRITE_ARTIFACT),
    )
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend,
        control=_control(service),
        workflow=WorkflowBlueprint(
            name="distinct-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="writer",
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
    assert seen_paths == ["node/a.txt", "node/b.txt"]
    stored = await service.get_session(session.id)
    ledger = stored.nodes["work"].latest_attempt().tool_executions
    assert len(ledger) == 2
    assert ledger[0].effect_request_id != ledger[1].effect_request_id
    assert ledger[0].metadata["intent_digest"] != ledger[1].metadata["intent_digest"]
    assert all("reused_result" not in item.metadata for item in ledger)


@pytest.mark.asyncio
async def test_tool_drain_does_not_reuse_failed_result(tmp_path) -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-1",
                        name="artifact.write_text",
                        arguments={"path": "node/out.txt", "content": "ok"},
                    ),
                    ToolCall(
                        id="tool-2",
                        name="artifact.write_text",
                        arguments={"path": "node/out.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
        ]
    )
    call_count = 0

    async def flaky_write(args, context):
        nonlocal call_count
        del args, context
        call_count += 1
        if call_count == 1:
            return ToolExecutionResult.fail("temporary failure")
        return ToolExecutionResult.ok({"value": call_count})

    tools = ToolRegistry(default_context=ToolContext(artifact_root=tmp_path, dry_run=False))
    tools.register_function(
        name="artifact.write_text",
        description="write text",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        handler=flaky_write,
        policy=ToolPolicy(risk_class=ToolRiskClass.WRITE_ARTIFACT),
    )
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend,
        control=_control(service),
        workflow=WorkflowBlueprint(
            name="failed-reuse-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="work",
                    role="writer",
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
    assert call_count == 2
    stored = await service.get_session(session.id)
    ledger = stored.nodes["work"].latest_attempt().tool_executions
    assert [item.status for item in ledger] == [
        ToolExecutionStatus.FAILED,
        ToolExecutionStatus.SUCCEEDED,
    ]
    assert all("reused_result" not in item.metadata for item in ledger)


@pytest.mark.asyncio
async def test_tool_result_trace_is_redacted_without_changing_model_input(tmp_path) -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-secret",
                        name="secret.tool",
                        arguments={"api_key": "input-secret", "topic": "x"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"used_tool": true}'),
            ScriptedTurn(content='{"text": "writer done"}'),
        ]
    )

    async def sensitive_tool(args, context):
        del args, context
        return ToolExecutionResult.ok(
            {
                "url": "https://example.com/artifact.png?signature=live-secret",
                "blob": "A" * 120,
            },
            metadata={"access_token": "live-token", "provider": "test"},
        )

    tools = ToolRegistry(default_context=ToolContext(artifact_root=tmp_path, dry_run=True))
    tools.register_function(
        name="secret.tool",
        description="returns sensitive payload",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        handler=sensitive_tool,
    )
    observer = ListObserver()
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend,
        control=_control(service),
        workflow=_linear_blueprint(),
        tool_provider=tools,
        tool_runner=tools,
        emitter=Emitter([observer]),
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    tool_message = backend.invocations[1]["messages"][-1]
    raw_content = tool_message.tool_results[0].content
    assert "live-secret" in raw_content
    assert "live-token" in raw_content
    assert "A" * 120 in raw_content

    started = next(
        event for event in observer.events if event.kind is ObservationEventKind.TOOL_CALL_STARTED
    )
    assert started.detail["arguments"]["api_key"] == "<redacted>"

    completed = next(
        event for event in observer.events if event.kind is ObservationEventKind.TOOL_CALL_COMPLETED
    )
    assert completed.detail["content_json"] is True
    assert completed.detail["content_redacted"] is True
    assert "live-secret" not in completed.detail["content_preview"]
    assert "live-token" not in completed.detail["content_preview"]
    assert "A" * 96 not in completed.detail["content_preview"]
    assert "<redacted-url>" in completed.detail["content_preview"]
    assert "<redacted-payload>" in completed.detail["content_preview"]
    assert completed.detail["content_keys"] == [
        "error",
        "metadata",
        "result",
        "success",
        "tool",
    ]
    stored = await service.get_session(session.id)
    ledger = stored.nodes["plan"].latest_attempt().tool_executions
    assert ledger[0].arguments["api_key"] == "<redacted>"
    assert "live-secret" not in ledger[0].result_preview["content_preview"]
    assert "live-token" not in ledger[0].result_preview["content_preview"]


@pytest.mark.asyncio
async def test_tool_runner_records_failed_tool_execution_in_ledger(tmp_path) -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="",
                tool_calls=(
                    ToolCall(
                        id="tool-fail",
                        name="failing.tool",
                        arguments={"api_key": "input-secret"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"handled": true}'),
            ScriptedTurn(content='{"text": "writer done"}'),
        ]
    )

    async def failing_tool(args, context):
        del args, context
        return ToolExecutionResult.fail(
            "provider failed",
            metadata={"access_token": "live-token"},
        )

    tools = ToolRegistry(default_context=ToolContext(artifact_root=tmp_path, dry_run=True))
    tools.register_function(
        name="failing.tool",
        description="returns an error",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        handler=failing_tool,
    )
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=backend,
        control=_control(service),
        workflow=_linear_blueprint(),
        tool_provider=tools,
        tool_runner=tools,
    )

    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    ledger = stored.nodes["plan"].latest_attempt().tool_executions

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert ledger[0].status is ToolExecutionStatus.FAILED
    assert ledger[0].is_error is True
    assert ledger[0].arguments["api_key"] == "<redacted>"
    assert "live-token" not in ledger[0].result_preview["content_preview"]


@pytest.mark.asyncio
async def test_max_steps_guard_raises() -> None:
    backend = MockProvider(scripted=[ScriptedTurn(content="{}")])
    agent = OrchestratorAgent(
        provider=backend,
        control=ControlPlane(SessionService(InMemorySessionStore())),
        workflow=_linear_blueprint(),
        max_steps=0,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError, match="max_steps"):
        await agent.run_session(session.id)


def test_workflow_graph_accessible() -> None:
    agent, _ = _wire()
    assert isinstance(agent.graph, WorkflowGraph)
    assert agent.workflow.name == "linear"


@pytest.mark.asyncio
async def test_unknown_execution_mode_fails_closed() -> None:
    """A removed/unknown execution_mode (e.g. the retired subagent_group) fails closed.

    Type-directed dispatch parses node config into NodeExecutionMode at the
    boundary; an unknown value raises ValueError rather than silently degrading
    or routing to a deleted path (DEV-09/10).
    """

    store = InMemorySessionStore()
    service = SessionService(store)
    workflow = WorkflowBlueprint(
            name="bogus-mode-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="bogus",
                    role="executor",
                    config={"execution_mode": "subagent_group"},
                ),
            ),
    )

    with pytest.raises(WorkflowAdmissionError, match=r"execution_mode.*subagent_group"):
        agent = OrchestratorAgent(provider=MockProvider(), control=_control(service), workflow=workflow)
        await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    assert await store.all_ids() == []


def test_resolve_node_execution_mode_routes_typed() -> None:
    """Typed dispatch parses config to the right NodeExecutionMode (DEV-09)."""
    from hydramind.orchestration import NodeExecutionMode
    from hydramind.orchestration.planning_contracts import resolve_node_execution_mode

    assert resolve_node_execution_mode({}) is NodeExecutionMode.DIRECT
    assert (
        resolve_node_execution_mode({"execution_mode": "direct"}) is NodeExecutionMode.DIRECT
    )
    assert (
        resolve_node_execution_mode({"execution_mode": "subagent"})
        is NodeExecutionMode.SUBAGENT
    )
    assert resolve_node_execution_mode({"execution_mode": "team"}) is NodeExecutionMode.TEAM
    assert (
        resolve_node_execution_mode({"mas_team": {}, "execution_mode": "team"})
        is NodeExecutionMode.TEAM
    )
    for bad in ("subagent_group", "bogus", "DIRECT"):
        with pytest.raises(ValueError, match="unknown node execution_mode"):
            resolve_node_execution_mode({"execution_mode": bad})


@pytest.mark.asyncio
async def test_subagent_tool_call_records_child_origin(tmp_path) -> None:
    service = SessionService(InMemorySessionStore())
    observer = ListObserver()
    tools = build_default_tool_registry(context=ToolContext(artifact_root=tmp_path, dry_run=True))
    provider = MockProvider(
        scripted=[
            ScriptedTurn(
                tool_calls=(
                    ToolCall(
                        id="child-tool-1",
                        name="artifact.write_text",
                        arguments={"path": "child/out.txt", "content": "ok"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content='{"subagent_tool_done": true}'),
        ]
    )
    agent = OrchestratorAgent(
        provider=provider,
        control=_control(service),
        workflow=WorkflowBlueprint(
            name="subagent-tool-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="delegate",
                    role="tool_child",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config={"execution_mode": "subagent",
                            "tools": [item.name for item in tools.tools_for("delegate")]},
                ),
            ),
        ),
        tool_provider=tools,
        tool_runner=tools,
        emitter=Emitter([observer]),
    )

    session = await agent.start_session(input_payload={"task": "write child output"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    parent_attempt = stored.nodes["delegate"].latest_attempt()
    assert parent_attempt is not None
    ledger = parent_attempt.tool_executions
    assert stored.durable_interactions == {}
    assert parent_attempt.episode_receipt is not None
    assert parent_attempt.admitted_outcome is not None
    child_execution_id = parent_attempt.id
    started = next(
        event
        for event in observer.events
        if event.kind is ObservationEventKind.TOOL_CALL_STARTED
        and event.execution_id == child_execution_id
    )
    completed = next(
        event
        for event in observer.events
        if event.kind is ObservationEventKind.TOOL_CALL_COMPLETED
        and event.execution_id == child_execution_id
    )
    model_started = next(
        event
        for event in observer.events
        if event.kind is ObservationEventKind.MODEL_INVOKE_STARTED
        and event.execution_id == child_execution_id
    )
    model_completed = next(
        event
        for event in observer.events
        if event.kind is ObservationEventKind.MODEL_INVOKE_COMPLETED
        and event.execution_id == child_execution_id
    )

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert (tmp_path / "child" / "out.txt").read_text(encoding="utf-8") == "ok"
    assert ledger[0].tool_name == "artifact.write_text"
    assert ledger[0].status is ToolExecutionStatus.SUCCEEDED
    assert ledger[0].execution_id == child_execution_id
    assert ledger[0].trace_id == parent_attempt.trace_id
    assert ledger[0].metadata["risk_class"] == "write_artifact"
    assert ledger[0].effect_request_id in stored.effect_requests
    assert ledger[0].metadata["effect_request_id"] == ledger[0].effect_request_id
    assert (
        stored.effect_requests[ledger[0].effect_request_id].execution_id
        == child_execution_id
    )
    assert parent_attempt.admitted_outcome.tool_evidence[0].effect_request_id == ledger[0].effect_request_id
    assert started.detail["execution_metadata"] == ledger[0].metadata
    assert completed.detail["execution_metadata"] == ledger[0].metadata
    assert model_started.trace_id == parent_attempt.trace_id
    assert model_completed.trace_id == parent_attempt.trace_id


@pytest.mark.asyncio
async def test_native_team_spec_runs_through_team_execution_bridge() -> None:
    service = SessionService(InMemorySessionStore())
    observer = ListObserver()
    team = TeamSpec(
        id="review-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol=CollaborationProtocol(),
        workspace=SharedWorkspace(id="shared-draft"),
    )
    node = PlanTaskSpec(
        key="collaborate",
        role="coordinator",
        team=team,
        execution_mode=NodeExecutionMode.TEAM,
    ).to_workflow_node()
    agent = OrchestratorAgent(
        provider=MockProvider(),
        control=_control(service),
        workflow=WorkflowBlueprint(name="native-team-flow", nodes=(node,)),
        emitter=Emitter([observer]),
    )

    session = await agent.start_session(input_payload={"topic": "native MAS"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    output = stored.nodes["collaborate"].latest_attempt().output
    collaboration = output["collaboration"]
    started = next(
        event
        for event in observer.events
        if event.kind is ObservationEventKind.MODEL_INVOKE_STARTED
        and event.detail.get("execution_mode") == "team"
    )
    completed = next(
        event
        for event in observer.events
        if event.kind is ObservationEventKind.MODEL_INVOKE_COMPLETED
        and event.detail.get("execution_mode") == "team"
    )

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    assert collaboration["mode"] == "team"
    assert collaboration["team_id"] == "review-team"
    assert collaboration["workspace"]["id"] == "shared-draft"
    assert [item["agent_id"] for item in collaboration["results"]] == [
        "writer",
        "reviewer",
    ]
    interaction = next(iter(stored.durable_interactions.values()))
    child_execution_ids = {turn.attempt_id for turn in interaction.turns}
    assert {item["subagent_id"] for item in collaboration["results"]} == (
        child_execution_ids
    )
    assert {item["execution_harness"] for item in collaboration["results"]} == {
        "HydraMindExecutionHarness"
    }
    assert started.detail["team_id"] == "review-team"
    assert started.detail["protocol"]["orchestration"] == "declared"
    assert completed.detail["workspace_id"] == "shared-draft"

    interaction_log = stored.metadata["interaction_log"]["entries"]
    assert [entry["event_kind"] for entry in interaction_log] == [
        InteractionLogEventKind.INTERACTION_STARTED.value,
        InteractionLogEventKind.TURN_STARTED.value,
        InteractionLogEventKind.TURN_COMPLETED.value,
        InteractionLogEventKind.MESSAGE_SENT.value,
        InteractionLogEventKind.TURN_STARTED.value,
        InteractionLogEventKind.TURN_COMPLETED.value,
        InteractionLogEventKind.MESSAGE_SENT.value,
        InteractionLogEventKind.INTERACTION_COMPLETED.value,
    ]
    assert {entry["interaction_id"] for entry in interaction_log} == {
        interaction.id
    }
    assert {entry["team_id"] for entry in interaction_log} == {"review-team"}
    assert {entry["workspace_id"] for entry in interaction_log} == {"shared-draft"}
    assert [entry["actor"] for entry in interaction_log if entry["actor"]] == [
        "writer",
        "writer",
        "writer",
        "reviewer",
        "reviewer",
        "reviewer",
    ]


@pytest.mark.asyncio
async def test_run_returns_complete_when_already_done() -> None:
    backend = MockProvider(scripted=[ScriptedTurn(content="{}"), ScriptedTurn(content="{}")])
    agent, _service = _wire(provider=backend)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    first = await agent.run_session(session.id)
    assert first.kind is RuntimeDecisionKind.COMPLETE
    again = await agent.run_session(session.id)
    assert again.kind is RuntimeDecisionKind.COMPLETE


@pytest.mark.asyncio
async def test_subagent_path_stamps_speaker_name_and_threads_context() -> None:
    provider = MockProvider(scripted=[ScriptedTurn(content='{"captured": true}')])
    agent = OrchestratorAgent(
        provider=provider,
        # The child turn needs a gate to be authorized; an unauthorized child
        # now propagates instead of failing the node (ADR-0015 D6).
        control=ControlPlane(SessionService(InMemorySessionStore()), gate_fn=_default_gate_fn()),
        workflow=WorkflowBlueprint(
            name="speaker-name-flow",
            nodes=(
                WorkflowNodeSpec(
                    key="delegate",
                    role="reviewer",
                    config={"execution_mode": "subagent"},
                ),
            ),
        ),
    )
    session = await agent.start_session(input_payload={"task": "review"}, orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    invocation = provider.invocations[-1]
    messages = invocation["messages"]
    # DEV-33: the producer stamps the acting agent's role as Message.name on the
    # turn it sends, so multi-speaker transcripts carry agent identity.
    assert messages[-1].name == "reviewer"


class _TurnLeaseRecoverySpyControl(ControlPlane):
    """ControlPlane that counts how often the loop recovers expired turn leases.

    S5b/S7b: proves the live scheduler loop invokes ``recover_expired_turn_leases``
    on each scheduling pass alongside node-execution recovery, without any live
    LLM or real lease expiry.
    """

    def __init__(self, service: SessionService) -> None:
        super().__init__(service, gate_fn=_default_gate_fn())
        self.turn_recovery_calls = 0

    async def recover_expired_turn_leases(self, session_id: str):  # type: ignore[override]
        self.turn_recovery_calls += 1
        return await super().recover_expired_turn_leases(session_id)


@pytest.mark.asyncio
async def test_run_session_loop_invokes_expired_turn_lease_recovery() -> None:
    # S7b GOAL 1: every scheduling pass calls turn-lease recovery so a crashed
    # mid-interaction turn becomes resumable in the LIVE loop (not only via a
    # direct API/test call). Deterministic + offline (MockProvider, spy control).
    backend = MockProvider(
        scripted=[
            ScriptedTurn(content='{"outline": "intro,body,conclusion"}'),
            ScriptedTurn(content='{"text": "full draft"}'),
        ]
    )
    service = SessionService(InMemorySessionStore())
    plane = _TurnLeaseRecoverySpyControl(service)
    agent = OrchestratorAgent(
        provider=backend,
        control=plane,
        workflow=_linear_blueprint(),
    )

    session = await agent.start_session(input_payload={"topic": "abstractions"}, orchestration=SessionOrchestration.DECLARED)
    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    # Two ready-node passes drive the two-node DAG; turn-lease recovery runs on
    # each pass (at least once per node executed).
    assert plane.turn_recovery_calls >= 2


@pytest.mark.asyncio
async def test_expired_turn_lease_becomes_resumable_through_run_session() -> None:
    """Declared TEAM's real admitted member claim still recovers in scheduling."""
    from datetime import UTC, datetime, timedelta

    from hydramind.control import durable_interaction_id
    from hydramind.control.interaction_state import TurnStatus
    class WorkerKilled(BaseException):
        pass
    class KilledOnce(MockProvider):
        first = True
        async def complete(self, *args, **kwargs):
            if self.first:
                self.first = False
                raise WorkerKilled("crashed after actual turn admission")
            return await super().complete(*args, **kwargs)
    backend = KilledOnce(scripted=[ScriptedTurn(content='{"outline":"ok"}'),
                                  ScriptedTurn(content='{"text":"draft"}')])
    store = InMemorySessionStore()
    service = SessionService(store)
    plane = _control(service)
    workflow = _linear_blueprint()
    team = TeamSpec(id="recover-team", members=(AgentSpec(id="writer", role="writer"),),
                    protocol={"topology": "pipeline"})
    workflow = workflow.model_copy(update={"nodes": tuple(
        spec.model_copy(update={"config": {"execution_mode": "team",
            "mas_team": team.model_dump(mode="json")}}) if spec.key == "plan" else spec
        for spec in workflow.nodes)})
    agent = OrchestratorAgent(provider=backend, control=plane, workflow=workflow)
    session = await agent.start_session(input_payload={"topic": "X"}, orchestration=SessionOrchestration.DECLARED)
    parent = await plane.open_node_execution(session.id, "plan", harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.LEASED, trace_id="prior-worker-trace")
    parent = await plane.grant_node_execution_lease(session.id, "plan", parent.id,
                                                  owner="dead-worker", ttl_seconds=300)
    with pytest.raises(WorkerKilled):
        # Invoke the real admitted member without the live host's exception
        # cleanup, modelling process death rather than a handled runtime error.
        await agent._invoke_for_node(session=session, node_key="plan", agent_role=workflow.nodes[0].role,
            node_config=workflow.nodes[0].config, execution_id=parent.id,
            trace_id=parent.trace_id, lease_token=parent.lease_token)
    interaction_id = durable_interaction_id(session.id, "plan", session.nodes["plan"].assignment_id)
    stored = await store.get(session.id)
    original = stored.durable_interactions[interaction_id]
    leased = original.turn_by_index(0)
    assert leased.status is TurnStatus.PENDING and leased.harness_id == agent._execution_harness.name
    assert leased.request_digest and leased.turn_lease_token
    past = datetime.now(UTC) - timedelta(seconds=60)
    stored.nodes["plan"].latest_attempt().lease_expires_at = past
    stored.durable_interactions[interaction_id] = original.model_copy(update={"turns": (
        leased.model_copy(update={"turn_lease_expires_at": past}),
    )})
    await store.put(stored)
    assert (await agent.run_session(session.id)).kind is RuntimeDecisionKind.COMPLETE
    interaction = await plane.get_durable_interaction(session.id, interaction_id)
    assert interaction.recovered_from_turn_index == 0
    assert interaction.turn_by_index(0).status is TurnStatus.COMPLETED
    assert interaction.turn_by_index(0).turn_lease_token is None
    assert len(backend.invocations) == 2
