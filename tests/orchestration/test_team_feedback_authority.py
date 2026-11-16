"""TEAM peers receive the same committed bytes before and after reconstruction."""

from __future__ import annotations

import json
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    InMemorySessionStore,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.harness import Message, StopReason, ToolCall, Usage
from hydramind.harness.base import InvocationResult
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.collaboration_runtime import NativeTeamInteractionRuntime
from hydramind.testing import MockProvider, ScriptedTurn
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry, _no_gate_control

PENDING_CALL = ToolCall(id="pending", name="test.echo", arguments={"value": 2})
CASES = [
    pytest.param("普通文字", False, "普通文字", id="text"),
    pytest.param('{"z": 1, "a": "中文"}', False, '{"a":"中文","z":1}', id="json"),
    pytest.param('{"text":"canonical","unexecuted_tool_calls":"business"}',
                 False, "canonical", id="business-string"),
    pytest.param('{"text":"canonical","unexecuted_tool_calls":{"business":"value"}}',
                 False, "canonical", id="business-object"),
    pytest.param('{"text":"","unexecuted_tool_calls":"business"}',
                 False, "", id="empty-business"),
    pytest.param('{"z":1,"unexecuted_tool_calls":{"business":"中文"}}', False,
                 '{"unexecuted_tool_calls":{"business":"中文"},"z":1}', id="json-business"),
    pytest.param("partial", True, "partial", id="pending-text"),
    pytest.param("", True, "", id="pending-empty"),
    pytest.param('{"answer":"中文"}', True, json.dumps({
        "answer": "中文", "unexecuted_tool_calls": [PENDING_CALL.model_dump()],
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":")), id="pending-json"),
]


def _first_script(content: str, pending: bool) -> list[ScriptedTurn]:
    final = ScriptedTurn(
        content=content, tool_calls=(PENDING_CALL,) if pending else (),
        stop_reason=StopReason.TOOL_USE if pending else StopReason.END_TURN,
        usage=Usage(input_tokens=13, output_tokens=5),
    )
    if not pending:
        return [final]
    return [ScriptedTurn(
        tool_calls=(ToolCall(id="executed", name="test.echo", arguments={"value": 1}),),
        stop_reason=StopReason.TOOL_USE, usage=Usage(input_tokens=11, output_tokens=3),
    ), final]


def _pipeline() -> tuple[TeamSpec, WorkflowBlueprint]:
    team = TeamSpec(
        id="feedback", members=(AgentSpec(id="first", role="first"),
                                 AgentSpec(id="second", role="second")),
        protocol={"topology": "pipeline"},
    )
    return team, WorkflowBlueprint(name="feedback", nodes=(WorkflowNodeSpec(
        key="work", role="coordinator", gate_policy=BUILTIN_NO_GATE_POLICY,
        config={"execution_mode": "team", "mas_team": team.model_dump(mode="json")},
    ),))


def _agent(provider, service, workflow, tools, observer=None):
    return OrchestratorAgent(
        provider, _no_gate_control(service), workflow,
        tool_provider=tools, tool_runner=tools, max_tool_rounds=1,
        emitter=Emitter([observer]) if observer is not None else None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("content,pending,expected", CASES)
async def test_pipeline_feedback_matches_committed_bytes(content, pending, expected) -> None:
    team, workflow = _pipeline()
    executed = []
    tools = _echo_registry(executed)
    provider = MockProvider(scripted=[*_first_script(content, pending), ScriptedTurn(content="done")])
    service = SessionService(InMemorySessionStore())
    observer = ListObserver()
    agent = _agent(provider, service, workflow, tools, observer)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.COMPLETED
    interaction = next(iter(stored.durable_interactions.values()))
    child = interaction.turns[0].admitted_outcome
    assert child is not None
    assert len(provider.invocations) == 2 + int(pending)
    assert executed == ([1] if pending else [])
    assert len(stored.effect_requests) == int(pending)
    assert len(child.model_invocations) == 1 + int(pending)
    assert [item.tool_call_id for item in child.tool_evidence] == (["executed"] if pending else [])
    if pending:
        assert child.report.output["unexecuted_tool_calls"] == [PENDING_CALL.model_dump()]
        assert sum(item.input_tokens for item in child.model_invocations) == 24
        assert sum(item.output_tokens for item in child.model_invocations) == 8
    elif "unexecuted_tool_calls" in content:
        assert child.report.output["unexecuted_tool_calls"] == json.loads(content)["unexecuted_tool_calls"]
    durable = next(message.content for message in interaction.messages if message.sender == "first")
    restored = NativeTeamInteractionRuntime.seed_from_durable(team=team, interaction=interaction)
    assert next(message.content for message in restored.facts.messages if message.sender == "first") == durable
    actual = next(message.content for message in provider.invocations[-1]["messages"]
                  if message.name == "first")
    assert actual == durable == expected
    result = stored.summary_output["work"]["collaboration"]["results"][0]
    assert result["content"] == result["summary"] == durable
    sent = [event for event in observer.events
            if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT and event.actor == "first"]
    assert len(sent) == 1 and sent[0].detail["content_preview"] == durable


class _FailSecondProvider(MockProvider):
    def __init__(self, scripted: list[ScriptedTurn]) -> None:
        super().__init__(scripted=scripted)
        self.failed_messages: list[Message] = []
        self.error = RuntimeError("second member unavailable")

    async def complete(self, messages: list[Message], **kwargs: Any) -> InvocationResult:
        if kwargs.get("role") == "second":
            self.failed_messages = list(messages)
            raise self.error
        return await super().complete(messages, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("content,pending,expected", CASES)
async def test_rebuilt_agent_reuses_committed_member_feedback(content, pending, expected) -> None:
    _, workflow = _pipeline()
    executed = []
    tools = _echo_registry(executed)
    service = SessionService(InMemorySessionStore())
    provider = _FailSecondProvider(_first_script(content, pending))
    agent = _agent(provider, service, workflow, tools)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError) as raised:
        await agent.run_session(session.id)
    assert raised.value is provider.error
    before = await service.get_session(session.id)
    interaction = next(iter(before.durable_interactions.values()))
    committed = interaction.turns[0].admitted_outcome
    assert committed is not None and interaction.turns[1].admitted_outcome is None
    durable = next(message.content for message in interaction.messages if message.sender == "first")
    assert len(provider.invocations) == 1 + int(pending)
    del agent

    resumed_provider = MockProvider(scripted=[ScriptedTurn(content="done after recovery")])
    rebuilt = _agent(resumed_provider, service, workflow, tools)
    await rebuilt.run_session(session.id)
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED
    assert next(iter(after.durable_interactions.values())).turns[0].admitted_outcome == committed
    assert executed == ([1] if pending else [])
    assert len(after.effect_requests) == int(pending)
    assert [call["role"] for call in resumed_provider.invocations] == ["second"]
    attempted = next(message.content for message in provider.failed_messages if message.name == "first")
    resumed = next(message.content for message in resumed_provider.invocations[0]["messages"]
                   if message.name == "first")
    assert attempted == resumed == durable == expected
    result = after.summary_output["work"]["collaboration"]["results"][0]
    assert result["resumed"] is True and result["content"] == durable


@pytest.mark.asyncio
async def test_session_main_receives_committed_feedback_with_actual_execution_header() -> None:
    from hydramind.orchestration import GoalDrivenOrchestratorAgent, GoalSpec
    from hydramind.orchestration.planning_contracts import validate_goal_workflow_proposal
    executed = []
    tools = _echo_registry(executed)
    provider = MockProvider(scripted=[
        ScriptedTurn(content=json.dumps({"tasks": [{"key": "work", "role": "worker_a",
            "execution_mode": "subagent", "tools": ["test.echo"]}]})),
        *_first_script("partial", True),
        ScriptedTurn(content='{"complete": true, "result_nodes": ["work"]}'),
    ])
    service = SessionService(InMemorySessionStore(), goal_workflow_admission=validate_goal_workflow_proposal)
    agent = GoalDrivenOrchestratorAgent(provider=provider, control=_no_gate_control(service),
        tool_provider=tools, tool_runner=tools, max_tool_rounds=1,
        max_decision_rounds=4, decision_rounds_threshold=0)
    session = await agent.start_goal(GoalSpec(objective="Read canonical Control feedback", available_tools=("test.echo",)))
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.COMPLETED
    assert stored.durable_interactions == {}
    [fact] = json.loads(provider.invocations[-1]["messages"][0].content)["node_facts"]
    parent = stored.nodes["work"].latest_attempt()
    assert parent.episode_receipt.result.invocation.content == "partial"
    assert json.loads(fact["output_summary"]) == parent.admitted_outcome.report.output
    assert fact["gate_id"] == parent.committed_gate_result.id
    assert parent.admitted_outcome.report.output["text"] == "partial"
    assert fact["assignment_id"] == parent.assignment_id
    assert fact["execution_id"] == parent.id and fact["trace_id"] == parent.trace_id
    assert fact["actor_id"] == fact["agent_role"] == "worker_a"
    assert fact["turn_facts"] == []
    assert len(provider.invocations) == 4 and executed == [1]
    child = parent.admitted_outcome
    assert child is not None and child.report.output["unexecuted_tool_calls"] == [PENDING_CALL.model_dump()]
    assert child.source_receipt_digest == parent.episode_receipt_digest
