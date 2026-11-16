"""M2-AGENT: actual shared loops, durable feedback and factory reconstruction."""
from __future__ import annotations

import inspect
import json

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    InMemorySessionStore,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.harness import MessageRole, ModelHint, StopReason, ToolCall, Usage
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    ModelGoalPlanner,
    OrchestratorAgent,
)
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    ExecutionHarnessDependencies,
    HydraMindExecutionHarness,
)
from hydramind.orchestration.planning import ORCHESTRATOR_INVOCATION_KEY
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.runtime import create_queued_goal_session, run_queued_goal_session_once
from hydramind.testing import MockProvider, ScriptedTurn
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry, _no_gate_control

PLAN = '{"name":"p","tasks":[{"key":"work","role":"writer","execution_mode":"direct"}]}'


def recording_factory(requests):
    class RecordingHarness(HydraMindExecutionHarness):
        async def run_episode(self, request):
            requests.append(request)
            return await super().run_episode(request)

    def build(deps: ExecutionHarnessDependencies):
        return RecordingHarness(provider=deps.provider, emitter=deps.emitter,
                                max_tool_rounds=deps.max_tool_rounds)
    return build


@pytest.mark.asyncio
async def test_main_uses_general_loop_with_identity_parameters_and_no_tool_permission() -> None:
    requests = []
    provider = MockProvider(scripted=[ScriptedTurn(
        content=PLAN, stop_reason=StopReason.TOOL_USE,
        tool_calls=(ToolCall(id="forbidden", name="not.allowed", arguments={}),),
    )])
    plan = await ModelGoalPlanner(
        provider, max_tokens=321, execution_harness_factory=recording_factory(requests),
    ).initial_plan(GoalSpec(objective="inspect this goal"))
    [request] = requests
    assert request.agent.id == request.agent.role == "orchestrator"
    assert "inspect this goal" in request.messages[0].content
    assert request.trace.session_id == "" and request.trace.node_key is None
    assert request.trace.execution_id is None
    assert request.tools == () and request.execute_tools is None
    [call] = provider.invocations
    assert call["role"] == "planner" and call["model_hint"] is ModelHint.POWERFUL
    assert call["max_tokens"] == 321
    assert plan.metadata[ORCHESTRATOR_INVOCATION_KEY]["trace_id"] == request.trace.trace_id
    assert plan.metadata[ORCHESTRATOR_INVOCATION_KEY]["harness_id"] == HydraMindExecutionHarness.name


@pytest.mark.asyncio
async def test_initial_refusal_links_actual_model_trace_without_creating_session() -> None:
    observer = ListObserver()
    store = InMemorySessionStore()
    agent = GoalDrivenOrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content="bad JSON")]),
        control=ControlPlane(SessionService(store)), max_decision_rounds=4,
        decision_rounds_threshold=0, emitter=Emitter([observer]),
    )
    with pytest.raises(PlannerOutputError):
        await agent.start_goal(GoalSpec(objective="refuse without session"))
    assert await store.all_ids() == []
    model = [e for e in observer.events if e.kind is ObservationEventKind.MODEL_INVOKE_COMPLETED]
    failed = [e for e in observer.events if e.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED]
    assert len(model) == len(failed) == 1
    assert model[0].session_id == failed[0].session_id == ""
    assert failed[0].trace_id == failed[0].detail["trace_id"] == model[0].trace_id
    assert failed[0].detail["harness_id"] == HydraMindExecutionHarness.name


@pytest.mark.asyncio
async def test_queued_reconstruction_keeps_factory_feedback_and_refusal_trace(tmp_path) -> None:
    requests = []
    factory = recording_factory(requests)
    observer = ListObserver()
    emitter = Emitter([observer])
    store = InMemorySessionStore()
    initial = await create_queued_goal_session(
        GoalSpec(objective="preserve authoritative feedback"),
        provider=MockProvider(scripted=[ScriptedTurn(content=PLAN)]), env_file=None,
        session_store=store, execution_harness_factory=factory, emitter=emitter,
        max_decision_rounds=4, decision_rounds_threshold=0,
        artifact_root=tmp_path,
    )
    assert len(requests) == 1
    provider = MockProvider(scripted=[
        ScriptedTurn(content='{"text":"durable-worker-evidence-931"}'),
        ScriptedTurn(content="bad JSON"),
        ScriptedTurn(content='{"complete":true,"result_nodes":["work"]}'),
    ])
    await run_queued_goal_session_once(
        session_id=initial.id, provider=provider, env_file=None, session_store=store,
        execution_harness_factory=factory, emitter=emitter, artifact_root=tmp_path,
    )
    stored = await store.get(initial.id)
    assert stored is not None and stored.status is SessionStatus.COMPLETED
    assert [request.agent.id for request in requests] == ["orchestrator", "writer", "orchestrator", "orchestrator"]
    assert len(provider.invocations) == 3
    for request in requests[2:]:
        assert "durable-worker-evidence-931" in request.messages[0].content
        assert "preserve authoritative feedback" in request.messages[0].content
        assert "bad JSON" not in request.messages[0].content
    events = [e for e in observer.events if e.kind in {
        ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED,
        ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED,
    }]
    by_trace = {e.trace_id: e for e in observer.events
                if e.kind is ObservationEventKind.MODEL_INVOKE_COMPLETED}
    assert len(events) == 3
    for event in events:
        assert event.session_id == initial.id
        assert event.trace_id == event.detail["trace_id"]
        actual = by_trace[event.trace_id]
        assert actual.actor == "orchestrator"
        assert event.detail["usage"] == actual.detail["usage"]
    assert stored.decision_rounds_used == 3


class ReasoningProvider(MockProvider):
    async def complete(self, messages, **kwargs):
        result = await super().complete(messages, **kwargs)
        if len(self.invocations) == 1:
            return result.model_copy(update={"reasoning_content": "original reasoning"})
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "subagent"])
async def test_direct_and_child_share_actual_loop_preserve_reasoning_pending_and_usage(mode) -> None:
    requests = []
    executed = []
    tools = _echo_registry(executed)
    provider = ReasoningProvider(scripted=[
        ScriptedTurn(content="act", stop_reason=StopReason.TOOL_USE,
                     tool_calls=(ToolCall(id="first", name="test.echo", arguments={"value": 1}),),
                     usage=Usage(input_tokens=11, output_tokens=3)),
        ScriptedTurn(content="partial", stop_reason=StopReason.TOOL_USE,
                     tool_calls=(ToolCall(id="pending", name="test.echo", arguments={"value": 2}),),
                     usage=Usage(input_tokens=13, output_tokens=5)),
    ])
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider, _no_gate_control(service), WorkflowBlueprint(name="tools", nodes=(
            WorkflowNodeSpec(key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY,
                             config={"execution_mode": mode, "tools": ["test.echo"]}),
        )), tool_provider=tools, tool_runner=tools, max_tool_rounds=1,
        execution_harness_factory=recording_factory(requests),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    outcome = stored.nodes["work"].latest_attempt().admitted_outcome
    assert executed == [1] and len(provider.invocations) == 2 and len(requests) == 1
    assert outcome.report.output["text"] == "partial"
    assert outcome.report.output["unexecuted_tool_calls"] == [
        {"id": "pending", "name": "test.echo", "arguments": {"value": 2}},
    ]
    assistant, tool = provider.invocations[1]["messages"][-2:]
    assert assistant.role is MessageRole.ASSISTANT
    assert assistant.reasoning_content == "original reasoning"
    assert assistant.tool_calls[0].id == tool.tool_results[0].tool_call_id == "first"
    assert len(stored.effect_requests) == 1
    assert sum(item.input_tokens for item in outcome.model_invocations) == 24
    assert sum(item.output_tokens for item in outcome.model_invocations) == 8
    if mode == "subagent":
        assert stored.durable_interactions == {}
        actual = stored.nodes["work"].latest_attempt()
        assert actual.episode_receipt is not None
        child = actual.admitted_outcome
        assert [item.round_no for item in child.model_invocations] == [0, 1]
        assert [item.tool_call_id for item in child.tool_evidence] == ["first"]
        assert all(item.trace_id == child.trace_id for item in child.model_invocations)
        assert outcome.tool_evidence == child.tool_evidence
        assert child.trace_event_refs == outcome.trace_event_refs


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["business field", {"business": "object"}])
@pytest.mark.parametrize("mode", ["subagent", "team"])
async def test_child_business_output_is_never_reinterpreted_as_tool_calls(mode, value) -> None:
    provider = MockProvider(scripted=[ScriptedTurn(content=json.dumps({
        "text": "result", "unexecuted_tool_calls": value,
    }))])
    config = {"execution_mode": mode}
    if mode == "team":
        config["mas_team"] = TeamSpec(
            id="one", members=(AgentSpec(id="member", role="writer"),),
            protocol={"topology": "pipeline"},
        ).model_dump(mode="json")
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(provider, _no_gate_control(service), WorkflowBlueprint(
        name="business-output", nodes=(WorkflowNodeSpec(
            key="work", role="writer", config=config, gate_policy=BUILTIN_NO_GATE_POLICY,
        ),),
    ))
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.COMPLETED
    child = (next(iter(stored.durable_interactions.values())).turns[0].admitted_outcome
             if mode == "team" else stored.nodes["work"].latest_attempt().admitted_outcome)
    assert child.report.output["unexecuted_tool_calls"] == value
    assert len(provider.invocations) == 1 and stored.effect_requests == {}


def test_shared_loop_contract_has_no_node_or_decision_dispatch() -> None:
    import hydramind.orchestration.agent_execution as runtime
    import hydramind.orchestration.agent_invocation as nodes
    import hydramind.orchestration.planning as planning

    assert not {"session", "node_key", "node_config", "delegation"}.intersection(
        ExecutionEpisodeRequest.model_fields
    )
    assert set(ExecutionHarnessDependencies.__dataclass_fields__) == {"provider", "emitter", "max_tool_rounds"}
    for module in (runtime, nodes, planning):
        assert ".complete(" not in inspect.getsource(module)
    assert not hasattr(HydraMindExecutionHarness, "run_decision_episode")


@pytest.mark.asyncio
async def test_main_rebuild_after_committed_member_uses_authoritative_feedback(tmp_path) -> None:
    from hydramind.control import RuntimeDecisionKind
    from hydramind.orchestration.goal_repair import returned_node_facts
    from hydramind.runtime import build_goal_runtime_bundle

    store = InMemorySessionStore()
    requests = []
    factory = recording_factory(requests)
    first_provider = MockProvider(scripted=[
        ScriptedTurn(content=PLAN),
        ScriptedTurn(content='{"text":"committed-before-main-rebuild-452"}'),
    ])
    first = build_goal_runtime_bundle(
        provider=first_provider, env_file=None, session_store=store,
        execution_harness_factory=factory, max_decision_rounds=4,
        decision_rounds_threshold=0, artifact_root=tmp_path,
    )
    session = await first.agent.start_goal(GoalSpec(objective="continue from durable member facts"))
    member_driver = await first.agent._agent_for_session(session.id)
    stopped = await member_driver.run_session(session.id)
    assert stopped.kind is RuntimeDecisionKind.READY_SET_EMPTY
    before = await store.get(session.id)
    assert before is not None and before.status is SessionStatus.RUNNING
    assert before.decision_rounds_used == 1
    member_attempt = before.nodes["work"].latest_attempt()
    assert member_attempt is not None and member_attempt.admitted_outcome is not None
    expected_facts = [fact.model_dump(mode="json") for fact in returned_node_facts(before)]
    assert expected_facts and "committed-before-main-rebuild-452" in expected_facts[0]["output_summary"]
    assert len(first_provider.invocations) == 2
    del first, member_driver

    next_provider = MockProvider(scripted=[ScriptedTurn(
        content='{"complete":true,"result_nodes":["work"]}',
    )])
    rebuilt = build_goal_runtime_bundle(
        provider=next_provider, env_file=None, session_store=store,
        execution_harness_factory=factory, max_decision_rounds=4,
        decision_rounds_threshold=0, artifact_root=tmp_path,
    )
    assert rebuilt.agent._agents == {}
    completed = await rebuilt.agent.run_session(session.id)
    assert completed.kind is RuntimeDecisionKind.COMPLETE
    assert len(next_provider.invocations) == 1
    assert [request.agent.id for request in requests] == ["orchestrator", "writer", "orchestrator"]
    resumed_prompt = json.loads(requests[-1].messages[0].content)
    assert resumed_prompt["goal"] == before.goal
    assert resumed_prompt["node_facts"] == expected_facts
    after = await store.get(session.id)
    assert after is not None and after.status is SessionStatus.COMPLETED
    assert after.decision_rounds_used == 2
    assert len(after.nodes["work"].attempts) == 1
    assert after.nodes["work"].latest_attempt().admitted_outcome == member_attempt.admitted_outcome
