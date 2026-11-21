"""The session main owns assignments; worker observations remain non-authoritative."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    CheckCategory,
    CheckStatus,
    ControlPlane,
    DecisionRefusedError,
    GateDisposition,
    GateEvaluatorResult,
    GateResult,
    GateRoute,
    NodeResolution,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    RuntimeDecisionKind,
    SafetyHalt,
    SessionService,
    SessionStatus,
    SqliteSessionStore,
)
from hydramind.control.gate_contracts import canonical_contract_digest
from hydramind.gating import GateRegistry
from hydramind.harness import MessageRole, StopReason, ToolCall, Usage
from hydramind.memory import (
    AgentTurnMemoryObserver,
    InMemoryMemoryStore,
    MemoryOriginKind,
    MemoryScope,
    MemoryWriteAuthority,
    build_episode_summary,
)
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.observability.event_details import AgentMessageSentDetail, AgentTurnDetail
from hydramind.orchestration import GoalDrivenOrchestratorAgent, GoalSpec
from hydramind.orchestration.execution_harness import HydraMindExecutionHarness
from hydramind.orchestration.goal_repair import returned_node_facts
from hydramind.orchestration.memory_context import (
    MemoryContextPolicy,
    MemoryContextQuery,
    MemoryContextRequest,
    StoreMemoryContextRetriever,
)
from hydramind.orchestration.planning_contracts import validate_goal_workflow_proposal
from hydramind.testing import MockProvider, ScriptedTurn
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry


def _task(key, role, *, tools=(), requires=()):
    return {
        "key": key, "role": role, "description": f"Assignment for {role}",
        "execution_mode": "subagent", "tools": list(tools), "requires": list(requires),
    }


def _agent(provider, store, tools, emitter, memory, *, gate_fn=None):
    service = SessionService(
        store, emitter=emitter, goal_workflow_admission=validate_goal_workflow_proposal,
    )
    default_gate = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()
    control = ControlPlane(service, gate_fn=gate_fn or default_gate)
    return GoalDrivenOrchestratorAgent(
        provider=provider, control=control, tool_provider=tools, tool_runner=tools,
        emitter=emitter, memory_retriever=StoreMemoryContextRetriever(memory),
        max_decision_rounds=5, decision_rounds_threshold=0, max_tool_rounds=4,
    )


def _messages(call):
    return json.dumps([message.model_dump(mode="json") for message in call["messages"]])


class _ReasoningProvider(MockProvider):
    async def complete(self, *args, **kwargs):
        result = await super().complete(*args, **kwargs)
        if result.tool_calls:
            return result.model_copy(update={
                "reasoning_content": f"worker-round-{result.tool_calls[0].id.removeprefix('call-')}",
            })
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", ["worker-a", "worker-b"])
@pytest.mark.parametrize("tool_rounds", [1, 3])
async def test_same_main_chooses_members_and_rebuilds_from_control_without_replaying(
    tmp_path, chosen, tool_rounds,
):
    successor = "worker-b" if chosen == "worker-a" else "worker-a"
    calls = []
    tools = _echo_registry(calls)
    memory = InMemoryMemoryStore()
    observer = ListObserver()
    emitter = Emitter([observer, AgentTurnMemoryObserver(MemoryWriteAuthority(memory))])
    policy = MemoryContextPolicy(enabled=True, queries=tuple(
        MemoryContextQuery(scope=MemoryScope.AGENT, scope_id=role)
        for role in (chosen, successor)
    ))
    path = tmp_path / "main-authority.sqlite"
    worker_text = f"committed-{chosen}-result-8401"
    first_provider = _ReasoningProvider(scripted=[
        ScriptedTurn(content=json.dumps({
            "name": "main-assignment-stream",
            "tasks": [_task("work", chosen, tools=("test.echo",))],
        })),
        *(ScriptedTurn(
            content=f"observation round {index}",
            stop_reason=StopReason.TOOL_USE,
            tool_calls=(ToolCall(id=f"call-{index}", name="test.echo", arguments={"value": index}),),
            usage=Usage(input_tokens=7, output_tokens=3),
        ) for index in range(tool_rounds)),
        ScriptedTurn(content=worker_text, usage=Usage(input_tokens=11, output_tokens=5)),
    ])
    first = _agent(first_provider, SqliteSessionStore(path), tools, emitter, memory)
    session = await first.start_goal(GoalSpec(
        objective="The main chooses a member, reads its committed result, and assigns the next work",
        available_tools=("test.echo",), memory_context=policy,
    ))
    member_driver = await first._agent_for_session(session.id)
    stop = await member_driver.run_session(session.id)
    assert stop.kind is RuntimeDecisionKind.READY_SET_EMPTY
    before = await first._control.service.get_session(session.id)
    assert before.decision_rounds_used == 1
    assert calls == list(range(tool_rounds))
    assert [call["role"] for call in first_provider.invocations] == [
        "planner", *([chosen] * (tool_rounds + 1)),
    ]
    for index in range(tool_rounds):
        assistant, result = first_provider.invocations[index + 2]["messages"][-2:]
        assert assistant.role is MessageRole.ASSISTANT and result.role is MessageRole.TOOL
        assert assistant.reasoning_content == f"worker-round-{index}"
        assert assistant.tool_calls[0].id == result.tool_results[0].tool_call_id == f"call-{index}"
        assert json.loads(result.tool_results[0].content)["result"] == {"echo": index}
    assert before.runtime_format == "node-execution-1"
    assert not hasattr(before, "durable_interactions")
    actual = before.nodes["work"].latest_attempt()
    child = actual.admitted_outcome
    assert actual.episode_receipt is not None
    assert child is not None and child.harness_id == HydraMindExecutionHarness.name
    assert child.execution_id == actual.id
    assert actual.node_spec_snapshot.role == chosen
    assert child.report.output == {"text": worker_text}
    assert len(child.model_invocations) == tool_rounds + 1
    assert len(child.tool_evidence) == tool_rounds
    expected_facts = [fact.model_dump(mode="json") for fact in returned_node_facts(before)]
    assert expected_facts[0]["assignment_id"] == before.nodes["work"].assignment_id

    worker_events = [event for event in observer.events if event.kind in {
        ObservationEventKind.AGENT_TURN_STARTED,
        ObservationEventKind.AGENT_TURN_COMPLETED,
        ObservationEventKind.AGENT_MESSAGE_SENT,
    }]
    assert [event.kind for event in worker_events] == [
        ObservationEventKind.AGENT_TURN_STARTED,
        ObservationEventKind.AGENT_TURN_COMPLETED,
        ObservationEventKind.AGENT_MESSAGE_SENT,
    ]
    for event in worker_events:
        detail = AgentTurnDetail.from_event_detail(event.detail)
        assert event.actor == chosen
        assert event.session_id == before.id and event.node_key == "work"
        assert event.execution_id == child.execution_id and event.trace_id == child.trace_id
        assert detail.schema_version == 2
        assert detail.assignment_id == actual.assignment_id
        for retired_key in ("interaction_id", "turn_index", "team_id", "topology", "workspace_id"):
            assert retired_key not in event.detail
    assert AgentMessageSentDetail.from_event_detail(worker_events[-1].detail).content_preview == worker_text
    records = await memory.scan(MemoryScope.AGENT, chosen)
    assert len(records) == 1 and records[0].origin.kind is MemoryOriginKind.OBSERVATION_MESSAGE
    excluded = await StoreMemoryContextRetriever(memory).retrieve(MemoryContextRequest(
        policy=policy, purpose="main",
    ))
    assert excluded.entries == ()
    assert [entry.reason_code for entry in excluded.exclusions] == ["observation_message"]
    del first, member_driver

    following_text = "successor-used-committed-evidence-8402"
    main_provider = MockProvider(scripted=[
        ScriptedTurn(content=json.dumps({
            "add_tasks": [_task("following", successor, requires=("work",))],
        })),
        ScriptedTurn(content=following_text),
        ScriptedTurn(content='{"complete":true,"result_nodes":["following"]}'),
    ])
    rebuilt = _agent(main_provider, SqliteSessionStore(path), tools, emitter, memory)
    result = await rebuilt.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    assert [call["role"] for call in main_provider.invocations] == ["planner", successor, "planner"]
    revise_input = json.loads(main_provider.invocations[0]["messages"][0].content)
    assert revise_input["node_facts"] == expected_facts
    assert worker_text in _messages(main_provider.invocations[1])
    complete_input = json.loads(main_provider.invocations[-1]["messages"][0].content)
    assert following_text in json.dumps(complete_input["node_facts"])
    assert all(not call["tools"] for call in main_provider.invocations if call["role"] == "planner")
    after = await rebuilt._control.service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED and after.decision_rounds_used == 3
    assert [fact.kind.value for fact in after.decisions] == ["plan", "revise", "complete"]
    assert all(fact.actor == "orchestrator" for fact in after.decisions)
    assert after.effect_requests == before.effect_requests
    assert after.runtime_format == "node-execution-1"
    assert not hasattr(after, "durable_interactions")
    assert all(len(node.attempts) == 1 for node in after.nodes.values())
    assert all(spec.config["execution_mode"] == "subagent" for spec in after.workflow_blueprint.nodes)
    assert calls == list(range(tool_rounds))
    assert len(await memory.scan(MemoryScope.AGENT, chosen)) == 1
    assert len(await memory.scan(MemoryScope.AGENT, successor)) == 1
    assert not any(event.kind is ObservationEventKind.AGENT_HANDOFF for event in observer.events)
    summary = build_episode_summary(observer.events)
    assert summary["agent_turn_counts"] == {chosen: 3, successor: 3}


def _application_declared_child_delivery_gate():
    """An explicit GateFn configuration, not the built-in NO_GATE registry behavior."""
    base_gate = GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()

    async def check(session, node, outcome):
        result = await base_gate(session, node, outcome)
        if (
            outcome.proposed_transitions[0].kind.value != "complete"
            or "worker_result==ready" not in session.goal["constraints"]
        ):
            return result
        passed = outcome.report.output == {"text": "ready"}
        fact = GateEvaluatorResult(
            evaluator_ref="application.worker_delivery",
            contract_ref="application.worker_delivery", contract_version="1",
            contract_digest=canonical_contract_digest({"declaration": "worker_result==ready"}),
            category=CheckCategory.DELIVERY,
            status=CheckStatus.PASSED if passed else CheckStatus.FAILED,
            evidence_refs=(outcome.canonical_digest(), f"goal://{session.id}/constraints/0"),
            reason_code="declared_exact_output_matches" if passed else "declared_exact_output_differs",
        )
        facts = (*result.evaluator_results, fact)
        authorized = all(item.status is CheckStatus.PASSED for item in facts)
        return GateResult.model_validate({
            **result.model_dump(), "evaluator_results": facts,
            "disposition": (GateDisposition.AUTHORIZE_PROPOSAL if authorized else GateDisposition.SAFETY_HALT),
            "authorized_proposal_digest": result.proposal_digest if authorized else None,
            "safety_halt": None if authorized else SafetyHalt(
                session_id=session.id, node_key=node.key, execution_id=outcome.execution_id,
                outcome_digest=outcome.canonical_digest(), original_proposal_digest=result.proposal_digest,
            ),
        })

    return check


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["redo", "replace", "fail_session"])
async def test_explicit_application_delivery_gate_and_real_harness_reach_r3_then_main_decides(
    tmp_path, resolution,
):
    observer = ListObserver()
    memory = InMemoryMemoryStore()
    tools = _echo_registry([])
    result_key = "replacement" if resolution == "replace" else "work"
    delta = {"resolution": resolution}
    if resolution == "replace":
        delta.update({
            "remove_task_keys": ["work"],
            "add_tasks": [_task("replacement", "worker-b")],
        })
    scripts = [
        ScriptedTurn(content=json.dumps({"tasks": [_task("work", "worker-a")]})),
        ScriptedTurn(content="not ready"),
        ScriptedTurn(content=json.dumps(delta)),
    ]
    if resolution != "fail_session":
        scripts += [ScriptedTurn(content="ready"), ScriptedTurn(content=json.dumps({
            "complete": True, "result_nodes": [result_key],
        }))]
    provider = MockProvider(scripted=scripts)
    agent = _agent(
        provider, SqliteSessionStore(tmp_path / "r5a.sqlite"), tools,
        Emitter([observer]), memory, gate_fn=_application_declared_child_delivery_gate(),
    )
    session = await agent.start_goal(GoalSpec(
        objective="Main handles a real child delivery refusal", constraints=("worker_result==ready",),
    ))
    driver = await agent._agent_for_session(session.id)
    stop = await driver.run_session(session.id)
    assert stop.kind is RuntimeDecisionKind.AWAIT_GATE
    assert stop.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    before = await agent._control.service.get_session(session.id)
    assert before.status is SessionStatus.WAITING_GATE and before.decision_rounds_used == 1
    assert before.runtime_format == "node-execution-1"
    assert not hasattr(before, "durable_interactions")
    actual = before.nodes["work"].latest_attempt()
    assert actual.episode_receipt is not None
    assert actual.admitted_outcome.harness_id == HydraMindExecutionHarness.name
    assert actual.admitted_outcome.report.output == {"text": "not ready"}
    gate = before.nodes["work"].latest_gate()
    assert not gate.execution_failed and gate.result.subject.proposal.kind.value == "complete"
    assert any(fact.category is CheckCategory.DELIVERY and fact.status is CheckStatus.FAILED
               for fact in gate.result.evaluator_results)
    # The actual Agent produced content; the message does not authorize delivery.
    [message] = [event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]
    assert message.detail["delivery_authorized"] is False

    refused_rounds = 0
    if resolution == "redo":
        reserved = await agent._control.reserve_decision_round(session.id)
        snapshot = reserved.model_dump_json()
        with pytest.raises(DecisionRefusedError):
            await agent._control.consume_orchestrator_decision(session.id, OrchestratorDecision(
                round=reserved.decision_rounds_used,
                trigger=OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
                expected_base_digest=reserved.workflow_digest,
                delta_digest=canonical_contract_digest({"resolution": "accept"}),
                gate_id=gate.id, resolution=NodeResolution.ACCEPT,
            ))
        assert (await agent._control.service.get_session(session.id)).model_dump_json() == snapshot
        assert reserved.decision_rounds_used == 2 and len(reserved.decisions) == 1
        refused_rounds = 1

    final = await agent.run_session(session.id)
    after = await agent._control.service.get_session(session.id)
    assert final.kind is (RuntimeDecisionKind.FAIL if resolution == "fail_session" else RuntimeDecisionKind.COMPLETE)
    assert after.decisions[1].resolution.value == resolution
    assert after.decisions[1].route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    assert after.decisions[1].trigger.value == "acceptance_failed"
    assert after.decision_rounds_used == (2 if resolution == "fail_session" else 3) + refused_rounds
    assert after.decisions[1].round == 2 + refused_rounds
    main_input = json.loads(provider.invocations[2]["messages"][0].content)
    assert main_input["decision"]["trigger"] == "acceptance_failed"
    assert "declared_exact_output_differs" in json.dumps(main_input["node_facts"])
    assert "not ready" in json.dumps(main_input["node_facts"])
    assert after.runtime_format == "node-execution-1"
    assert not hasattr(after, "durable_interactions")
    assert not any(event.kind is ObservationEventKind.AGENT_HANDOFF for event in observer.events)
    if resolution != "fail_session":
        assert after.status is SessionStatus.COMPLETED
        assert after.nodes[result_key].latest_attempt().output == {"text": "ready"}
        assert len([event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]) == 2
    else:
        assert after.status is SessionStatus.FAILED
        assert len(provider.invocations) == 3 and after.runtime_format == "node-execution-1"


@pytest.mark.asyncio
async def test_parent_commit_crash_reuses_child_without_reemitting_agent_memory(tmp_path, monkeypatch):
    calls = []
    tools = _echo_registry(calls)
    memory = InMemoryMemoryStore()
    observer = ListObserver()
    emitter = Emitter([observer, AgentTurnMemoryObserver(MemoryWriteAuthority(memory))])
    path = tmp_path / "child-committed-parent-crashed.sqlite"
    provider = MockProvider(scripted=[
        ScriptedTurn(content=json.dumps({"tasks": [_task("work", "worker-a", tools=("test.echo",))]})),
        ScriptedTurn(stop_reason=StopReason.TOOL_USE, tool_calls=(
            ToolCall(id="single-effect", name="test.echo", arguments={"value": 91}),
        )),
        ScriptedTurn(content="child-committed-before-parent-crash-8411"),
    ])
    first = _agent(provider, SqliteSessionStore(path), tools, emitter, memory)
    session = await first.start_goal(GoalSpec(
        objective="Recover the same admitted assignment without repeating a child",
        available_tools=("test.echo",),
    ))

    async def crash_before_parent_commit(*args, **kwargs):
        raise RuntimeError("parent-commit-crash-8412")

    monkeypatch.setattr(first._control, "consume_execution_outcome", crash_before_parent_commit)
    with pytest.raises(RuntimeError, match="parent-commit-crash-8412"):
        await first.run_session(session.id)
    before = await first._control.service.get_session(session.id)
    actual = before.nodes["work"].latest_attempt()
    assert actual.status.value == "running" and actual.lease_token is None
    assert actual.episode_receipt is not None and actual.admitted_outcome is None
    assert before.runtime_format == "node-execution-1"
    assert not hasattr(before, "durable_interactions")
    assert calls == [91] and len(before.effect_requests) == 1
    first_events = [event for event in observer.events if event.kind in {
        ObservationEventKind.AGENT_TURN_STARTED,
        ObservationEventKind.AGENT_TURN_COMPLETED,
        ObservationEventKind.AGENT_MESSAGE_SENT,
    }]
    assert len(first_events) == 1
    assert await memory.scan(MemoryScope.AGENT, "worker-a") == []

    rebuilt_provider = MockProvider(scripted=[ScriptedTurn(content=(
        '{"complete":true,"result_nodes":["work"]}'
    ))])
    rebuilt = _agent(rebuilt_provider, SqliteSessionStore(path), tools, emitter, memory)
    result = await rebuilt.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    after = await rebuilt._control.service.get_session(session.id)
    assert after.nodes["work"].assignment_id == before.nodes["work"].assignment_id
    assert [attempt.status.value for attempt in after.nodes["work"].attempts] == ["succeeded"]
    assert after.nodes["work"].latest_attempt().id == actual.id
    assert after.runtime_format == "node-execution-1"
    assert not hasattr(after, "durable_interactions")
    assert after.effect_requests == before.effect_requests and calls == [91]
    assert [call["role"] for call in rebuilt_provider.invocations] == ["planner"]
    assert [event for event in observer.events if event.kind in {
        ObservationEventKind.AGENT_TURN_STARTED,
        ObservationEventKind.AGENT_TURN_COMPLETED,
        ObservationEventKind.AGENT_MESSAGE_SENT,
    }][:1] == first_events
    assert len([event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]) == 1
    [entry] = await memory.scan(MemoryScope.AGENT, "worker-a")
    await rebuilt.run_session(session.id)
    assert await memory.scan(MemoryScope.AGENT, "worker-a") == [entry]


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "canonical"), [
    ("plain authoritative content", "plain authoritative content"),
    ("", ""),
    ('{"text":""}', ""),
    ('{"z":1,"a":"中"}', '{"a":"中","z":1}'),
])
async def test_subagent_observation_is_the_committed_canonical_message(tmp_path, raw, canonical):
    memory = InMemoryMemoryStore()
    observer = ListObserver()
    emitter = Emitter([observer, AgentTurnMemoryObserver(MemoryWriteAuthority(memory))])
    provider = MockProvider(scripted=[
        ScriptedTurn(content=json.dumps({"tasks": [_task("work", "worker-a")]})),
        ScriptedTurn(content=raw),
        ScriptedTurn(content='{"complete":true,"result_nodes":["work"]}'),
    ])
    agent = _agent(provider, SqliteSessionStore(tmp_path / "canonical.sqlite"), _echo_registry([]), emitter, memory)
    session = await agent.start_goal(GoalSpec(objective="Preserve accepted child content in observations"))
    assert (await agent.run_session(session.id)).kind is RuntimeDecisionKind.COMPLETE
    after = await agent._control.service.get_session(session.id)
    from hydramind.control.episode_contracts import episode_result_content
    assert after.runtime_format == "node-execution-1"
    assert not hasattr(after, "durable_interactions")
    outcome = after.nodes["work"].latest_attempt().admitted_outcome
    [event] = [event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]
    [record] = await memory.scan(MemoryScope.AGENT, "worker-a")
    assert episode_result_content(outcome) == canonical
    assert AgentMessageSentDetail.from_event_detail(event.detail).content_preview == canonical
    assert record.value["content_preview"] == canonical
    assert record.origin.kind is MemoryOriginKind.OBSERVATION_MESSAGE
