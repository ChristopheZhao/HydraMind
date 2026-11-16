"""Actual Agent receipt recovery keeps one source and never reruns the Agent."""
from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    AttemptStatus,
    ControlPlane,
    ExecutionLeaseMode,
    NodeStatus,
    RuntimeDecisionKind,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness import StopReason, ToolCall, Usage
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.agent_invocation import execution_request_payload
from hydramind.testing import MockProvider, ScriptedTurn
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry


def _workflow(*, tools=(), actor="worker"):
    return WorkflowBlueprint(name="m3-single", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY,
        config={"execution_mode": "subagent", "tools": list(tools),
                "mas_agent": {"id": actor, "role": "worker", "instructions": "do the task"}},
    ),))


def _wire(path, provider, *, builder=None, tools=None, observer=None, gate_fn=None, workflow=None):
    service = SessionService(SqliteSessionStore(path))
    control = ControlPlane(service, gate_fn=gate_fn or GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn())
    agent = OrchestratorAgent(provider, control,
        workflow or _workflow(tools=("test.echo",) if tools else (), actor="named-worker"),
        report_builder=builder, tool_provider=tools, tool_runner=tools,
        emitter=Emitter([observer]) if observer else None,
    )
    return agent, control


@pytest.mark.asyncio
async def test_receipt_sqlite_resume_keeps_actual_identity_and_successful_effect(tmp_path):
    path = tmp_path / "single.sqlite"
    effects = []
    tools = _echo_registry(effects)
    observer = ListObserver()
    builder_calls = []

    def interrupted_report(node_key, role, invocation):
        builder_calls.append(invocation.content)
        raise RuntimeError("report process interrupted")

    provider = MockProvider(scripted=[
        ScriptedTurn(stop_reason=StopReason.TOOL_USE,
            tool_calls=(ToolCall(id="call-1", name="test.echo", arguments={"value": 7}),),
            usage=Usage(input_tokens=5, output_tokens=2)),
        ScriptedTurn(content="actual final content", usage=Usage(input_tokens=8, output_tokens=4)),
    ])
    agent, control = _wire(path, provider, builder=interrupted_report, tools=tools, observer=observer)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError, match="report process interrupted"):
        await agent.run_session(session.id)
    paused = await control.service.get_session(session.id)
    attempt = paused.nodes["work"].latest_attempt()
    assert attempt is not None and attempt.status is AttemptStatus.RUNNING
    assert paused.nodes["work"].status is NodeStatus.RUNNING
    assert attempt.episode_receipt is not None and attempt.episode_receipt_digest
    assert attempt.admitted_outcome is None and attempt.committed_gate_result is None
    assert attempt.lease_token is None
    assert paused.durable_interactions == {}
    assert len(provider.invocations) == 2 and len(effects) == 1
    assert all(item.execution_id == attempt.id for item in attempt.tool_executions)
    receipt_json = attempt.episode_receipt.model_dump_json()
    assert not any(event.kind is ObservationEventKind.AGENT_MESSAGE_SENT for event in observer.events)

    rebuilt_provider = MockProvider()
    rebuilt, rebuilt_control = _wire(path, rebuilt_provider, tools=tools, observer=observer)
    result = await rebuilt.run_session(session.id, execution_owner="new-host")
    assert result.kind is RuntimeDecisionKind.COMPLETE
    completed = await rebuilt_control.service.get_session(session.id)
    final = completed.nodes["work"].latest_attempt()
    assert final is not None and len(completed.nodes["work"].attempts) == 1
    assert final.id == attempt.id and final.trace_id == attempt.trace_id
    assert final.episode_receipt.model_dump_json() == receipt_json
    assert final.admitted_outcome.execution_id == attempt.id
    assert final.admitted_outcome.source_receipt_digest == attempt.episode_receipt_digest
    assert final.admitted_outcome.model_invocations == attempt.episode_receipt.result.model_invocations
    assert final.admitted_outcome.tool_evidence == attempt.episode_receipt.result.tool_evidence
    assert rebuilt_provider.invocations == [] and len(effects) == 1
    messages = [event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]
    assert len(messages) == 1 and messages[0].execution_id == attempt.id
    assert messages[0].actor == "named-worker" and messages[0].detail["role"] == "worker"
    assert messages[0].detail["delivery_authorized"] is True
    assert "interaction_id" not in messages[0].detail
    assert len(builder_calls) == 1
    await rebuilt.run_session(session.id)
    assert len([event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["content", "usage", "snapshot", "expected"])
async def test_corrupt_receipt_refuses_before_spawn_model_and_writes(tmp_path, changed):
    path = tmp_path / "corrupt.sqlite"
    def fail_report(*args):
        raise RuntimeError("pause")
    agent, control = _wire(path, MockProvider(scripted=[ScriptedTurn(content="durable")]),
                           builder=fail_report)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError, match="pause"):
        await agent.run_session(session.id)
    corrupt = await control.service.get_session(session.id)
    attempt = corrupt.nodes["work"].latest_attempt()
    if changed == "content":
        attempt.episode_receipt = attempt.episode_receipt.model_copy(update={"result":
            attempt.episode_receipt.result.model_copy(update={"invocation":
                attempt.episode_receipt.result.invocation.model_copy(update={"content": "forged"})})})
    elif changed == "usage":
        attempt.episode_receipt = attempt.episode_receipt.model_copy(update={"result":
            attempt.episode_receipt.result.model_copy(update={"invocation":
                attempt.episode_receipt.result.invocation.model_copy(update={"usage": Usage(input_tokens=999)})})})
    elif changed == "snapshot":
        attempt.node_spec_snapshot = None
    else:
        attempt.episode_receipt_digest = None
    await SqliteSessionStore(path).put(corrupt)
    before = await control.service.get_session(session.id)
    provider = MockProvider()
    rebuilt, _ = _wire(path, provider)
    with pytest.raises((RuntimeError, ValueError)):
        await rebuilt.run_session(session.id)
    after = await control.service.get_session(session.id)
    assert provider.invocations == [] and after.version == before.version
    assert len(after.nodes["work"].attempts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["request", "claim", "harness", "trace", "assignment"])
async def test_fresh_raw_spawn_refuses_wrong_source_before_model(tmp_path, monkeypatch, changed):
    path = tmp_path / "fresh.sqlite"
    provider = MockProvider()
    agent, control = _wire(path, provider)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    request = await agent._node_invoker.prepare_request(session=session, node_key="work", trace_id="original")
    attempt = await control.open_node_execution(session.id, "work",
        harness_id=agent._execution_harness.name, lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="original", request_payload=execution_request_payload(request), lease_owner="host")
    request = request.model_copy(update={"trace": request.trace.model_copy(update={"execution_id": attempt.id})})
    token = attempt.lease_token
    harness = agent._execution_harness
    if changed == "request":
        request = request.model_copy(update={"agent": request.agent.model_copy(update={"instructions": "forged"})})
    elif changed == "claim":
        token = "stale-token"
    elif changed == "assignment":
        request = request.model_copy(update={"trace": request.trace.model_copy(update={
            "assignment_id": "foreign-assignment",
        })})
    elif changed == "trace":
        request = request.model_copy(update={"trace": request.trace.model_copy(update={"trace_id": "forged"})})
    else:
        class WrongHarness:
            name = "wrong-harness"
            async def run_episode(self, request):
                pytest.fail("wrong harness must never run")
        harness = WrongHarness()
    async def forbidden_spawn(*args, **kwargs):
        pytest.fail("invalid actual scope must fail before spawn")
    monkeypatch.setattr(agent._subagent_spawner, "spawn", forbidden_spawn)
    before = await control.service.get_session(session.id)
    with pytest.raises(RuntimeError):
        await agent._execution.invoke_subagent(request=request, harness=harness, lease_token=token)
    after = await control.service.get_session(session.id)
    assert provider.invocations == [] and after.version == before.version


@pytest.mark.asyncio
async def test_normal_chain_builds_report_once_and_keeps_rich_receipt_values(tmp_path):
    class RichProvider(MockProvider):
        async def complete(self, *args, **kwargs):
            result = await super().complete(*args, **kwargs)
            return result.model_copy(update={"reasoning_content": "private reasoning kept",
                                            "raw": {"sdk-object": object()}})
    built = []
    def report(node_key, role, invocation):
        built.append((role, invocation.content))
        return AgentReport(node_key=node_key, agent_id=role, output={"text": "transformed report"})
    observer = ListObserver()
    provider = RichProvider(scripted=[ScriptedTurn(content="raw original", model_id="model-actual",
        usage=Usage(input_tokens=11, output_tokens=9))])
    agent, control = _wire(tmp_path / "rich.sqlite", provider, builder=report, observer=observer)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    assert (await agent.run_session(session.id)).kind is RuntimeDecisionKind.COMPLETE
    final = await control.service.get_session(session.id)
    attempt = final.nodes["work"].latest_attempt()
    invocation = attempt.episode_receipt.result.invocation
    assert built == [("worker", "raw original")]
    assert invocation.content == "raw original" and invocation.reasoning_content == "private reasoning kept"
    assert invocation.raw == {} and invocation.model_id == "model-actual"
    assert invocation.usage == Usage(input_tokens=11, output_tokens=9)
    assert attempt.admitted_outcome.final_result == "transformed report"
    assert attempt.episode_receipt.trace.assignment_id == attempt.assignment_id
    assert final.summary_output == {"work": {"text": "transformed report"}}
    [message] = [event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]
    assert message.detail["content_preview"] == "transformed report"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["subagent", "direct", "team"])
async def test_single_claim_heartbeat_covers_slow_final_gate(tmp_path, monkeypatch, mode):
    import asyncio
    from datetime import UTC, datetime, timedelta

    import hydramind.control.session_service as service_module
    current_time = datetime.now(UTC)
    monkeypatch.setattr(service_module, "_now", lambda: current_time)
    barrier = asyncio.Event()
    final_gate_entered = asyncio.Event()
    ticks = []
    final_ticks = []
    gate_calls = []
    base = GateRegistry(profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
                        profile_version=BUILTIN_NO_GATE_POLICY.profile_version).to_gate_fn()
    async def slow_gate(session, node, outcome):
        if outcome.execution_id == node.latest_attempt().id:
            gate_calls.append(outcome.execution_id)
            final_gate_entered.set()
            await asyncio.wait_for(barrier.wait(), timeout=10)
        return await base(session, node, outcome)
    provider = MockProvider(scripted=[ScriptedTurn(content="completed")])
    from hydramind.mas import AgentSpec, TeamSpec
    config = {"execution_mode": mode, "tools": []}
    if mode == "team":
        config["mas_team"] = TeamSpec(id="declared", members=(AgentSpec(id="member", role="worker"),),
            protocol={"topology": "pipeline"}).model_dump(mode="json")
    workflow = WorkflowBlueprint(name="slow-final", nodes=(WorkflowNodeSpec(
        key="work", role="worker", config=config, gate_policy=BUILTIN_NO_GATE_POLICY),))
    agent, control = _wire(tmp_path / "heartbeat.sqlite", provider, gate_fn=slow_gate, workflow=workflow)
    original_heartbeat = control.heartbeat_node_execution_lease
    async def record_heartbeat(session_id, execution_id, *, lease_token, ttl_seconds=300):
        nonlocal current_time
        current_time += timedelta(seconds=0.5)
        tick = await original_heartbeat(session_id, execution_id, lease_token=lease_token, ttl_seconds=ttl_seconds)
        ticks.append(tick)
        if final_gate_entered.is_set():
            final_ticks.append(tick)
            if len(final_ticks) >= 3:
                barrier.set()
        return tick
    monkeypatch.setattr(control, "heartbeat_node_execution_lease", record_heartbeat)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    original_expiry = current_time + timedelta(seconds=1)
    result = await agent.run_session(session.id, execution_owner="host", lease_ttl_seconds=1,
                                    lease_heartbeat_interval_seconds=0.01)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    after = await control.service.get_session(session.id)
    assert len(after.nodes["work"].attempts) == 1 and len(provider.invocations) == 1
    assert len(final_ticks) >= 3 and len({tick.lease_token for tick in ticks}) == 1
    assert ticks[-1].last_heartbeat_at > original_expiry
    actual = after.nodes["work"].latest_attempt()
    assert gate_calls == [actual.id]
    assert ticks[-1].last_heartbeat_at >= ticks[0].last_heartbeat_at + timedelta(seconds=1)
    assert actual.admitted_outcome.lease_token == ticks[0].lease_token


@pytest.mark.asyncio
async def test_safety_stop_committed_before_return_error_is_noop_on_interrupt(tmp_path, monkeypatch):
    from hydramind.control import (
        CheckCategory,
        CheckStatus,
        GateDisposition,
        GateEvaluatorResult,
        GateResult,
        SafetyHalt,
    )
    from hydramind.control.gate_contracts import canonical_contract_digest
    base = GateRegistry(profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
                        profile_version=BUILTIN_NO_GATE_POLICY.profile_version).to_gate_fn()
    async def refused(session, node, outcome):
        result = await base(session, node, outcome)
        fact = GateEvaluatorResult(evaluator_ref="application.delivery", contract_ref="delivery",
            contract_version="1", contract_digest=canonical_contract_digest({"delivery": "reject"}),
            category=CheckCategory.DELIVERY, status=CheckStatus.FAILED,
            reason_code="application_delivery_failed")
        return GateResult.model_validate({**result.model_dump(),
            "evaluator_results": (*result.evaluator_results, fact),
            "disposition": GateDisposition.SAFETY_HALT, "authorized_proposal_digest": None,
            "safety_halt": SafetyHalt(session_id=session.id, node_key=node.key,
                execution_id=outcome.execution_id, outcome_digest=outcome.canonical_digest(),
                original_proposal_digest=result.proposal_digest)})
    provider = MockProvider(scripted=[ScriptedTurn(content="actual content")])
    agent, control = _wire(tmp_path / "final-put.sqlite", provider, gate_fn=refused)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    original_consume = control.consume_execution_outcome
    committed = []
    injected = RuntimeError("final put succeeded but return failed")
    async def store_then_error(*args, **kwargs):
        await original_consume(*args, **kwargs)
        committed.append((await control.service.get_session(session.id)).model_dump_json())
        raise injected
    monkeypatch.setattr(control, "consume_execution_outcome", store_then_error)
    with pytest.raises(RuntimeError) as exc:
        await agent.run_session(session.id)
    assert exc.value is injected
    after = await control.service.get_session(session.id)
    assert after.model_dump_json() == committed[0]
    assert after.nodes["work"].latest_attempt().status is AttemptStatus.RUNNING
    assert after.nodes["work"].latest_attempt().lease_token is None
    assert (await agent.run_session(session.id)).kind is RuntimeDecisionKind.AWAIT_GATE
    assert len(provider.invocations) == 1


@pytest.mark.asyncio
async def test_same_role_agents_keep_distinct_instructions_and_explicit_tool_subset(tmp_path):
    from hydramind.harness import ToolSpec
    class AvailableTools:
        def tools_for(self, node_key):
            return [ToolSpec(name=name, description=name, input_schema={}) for name in ("read", "write")]
    workflow = WorkflowBlueprint(name="same-role", nodes=tuple(
        WorkflowNodeSpec(key=key, role="writer", requires=() if index == 0 else ("first",),
            gate_policy=BUILTIN_NO_GATE_POLICY,
            config={"execution_mode": "subagent", "tools": ["read", "write"],
                    "mas_agent": {"id": key, "role": "writer", "instructions": instruction,
                                  "tools": [tool]}})
        for index, (key, instruction, tool) in enumerate([
            ("first", "first exact instructions", "read"),
            ("second", "second exact instructions", "write"),
        ])
    ))
    observer = ListObserver()
    provider = MockProvider(scripted=[ScriptedTurn(content="first result"), ScriptedTurn(content="second result")])
    service = SessionService(SqliteSessionStore(tmp_path / "same-role.sqlite"))
    control = ControlPlane(service, gate_fn=GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version).to_gate_fn())
    agent = OrchestratorAgent(provider, control, workflow, tool_provider=AvailableTools(), emitter=Emitter([observer]))
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    assert (await agent.run_session(session.id)).kind is RuntimeDecisionKind.COMPLETE
    assert [call["role"] for call in provider.invocations] == ["writer", "writer"]
    assert [call["system"] for call in provider.invocations] == ["first exact instructions", "second exact instructions"]
    assert [[tool.name for tool in call["tools"]] for call in provider.invocations] == [["read"], ["write"]]
    messages = [event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]
    assert [event.actor for event in messages] == ["first", "second"]
    assert [event.detail["role"] for event in messages] == ["writer", "writer"]


@pytest.mark.asyncio
async def test_final_claim_release_does_not_cancel_slow_observation(tmp_path):
    import asyncio
    class SlowObserver(ListObserver):
        async def on_event(self, event):
            if event.kind is ObservationEventKind.AGENT_TURN_COMPLETED:
                await asyncio.sleep(0.12)
            await super().on_event(event)
    observer = SlowObserver()
    provider = MockProvider(scripted=[ScriptedTurn(content="final")])
    agent, _control = _wire(tmp_path / "slow-observer.sqlite", provider, observer=observer)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    assert (await agent.run_session(session.id, lease_heartbeat_interval_seconds=0.02)).kind is RuntimeDecisionKind.COMPLETE
    assert len([event for event in observer.events if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT]) == 1
    assert len(provider.invocations) == 1
