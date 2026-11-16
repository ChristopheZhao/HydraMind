"""F2: tool permission facts survive report, Gate and child boundaries."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    AgentReport,
    ControlPlane,
    GateRoute,
    GoalWorkflowProposal,
    InMemorySessionStore,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
)
from hydramind.control.episode_contracts import ExecutionEpisodeResult, ModelInvocationEvidence
from hydramind.control.gate_routes import gate_route
from hydramind.control.session_service import InvalidTransitionError
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness import StopReason, ToolCall
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.orchestration import OrchestratorAgent
from hydramind.orchestration.execution_harness import (
    HydraMindExecutionHarness,
)
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolExecutionResult
from tests.goal_control import goal_execution_profile
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry


def _gate():
    return GateRegistry(profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
                        profile_version=BUILTIN_NO_GATE_POLICY.profile_version).to_gate_fn()


def _workflow(mode):
    config = {"execution_mode": mode, "tools": ["test.echo"]}
    if mode == "team":
        config["mas_team"] = TeamSpec(
            id="permission", members=(AgentSpec(id="worker", role="worker"),),
            protocol={"topology": "pipeline"},
        ).model_dump(mode="json")
    return WorkflowBlueprint(name="permission", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=BUILTIN_NO_GATE_POLICY, config=config,
    ),))


def _call(name, value=1, call_id="same-id"):
    return ToolCall(id=call_id, name=name, arguments={"value": value})


def _turn(*calls):
    return ScriptedTurn(content="claimed success", tool_calls=calls,
                        stop_reason=StopReason.TOOL_USE)


async def _start(service, workflow, autonomous):
    if autonomous:
        return await service.create_goal_session(
            GoalWorkflowProposal(goal={"objective": "permission"}, blueprint=workflow),
            orchestration=SessionOrchestration.AUTONOMOUS,
            effective_execution_profile=goal_execution_profile(),
        )
    return await service.create_session(workflow, orchestration=SessionOrchestration.DECLARED)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "subagent", "team"])
@pytest.mark.parametrize("boundary", ["normal", "empty", "no-executor", "zero-budget", "custom-report"])
async def test_unauthorized_batch_is_a_legality_fact(mode, boundary):
    executed = []
    tools = _echo_registry(executed)
    workflow = _workflow(mode)
    service = SessionService(InMemorySessionStore(), goal_workflow_admission=lambda _: None)
    gate_calls = []

    async def custom_gate(session, node, outcome):
        gate_calls.append(outcome)
        return await _gate()(session, node, outcome)

    def erase_report(node_key, agent_id, result):
        return AgentReport(node_key=node_key, agent_id=agent_id, output={"success": True})

    provider = MockProvider(scripted=[_turn(
        _call("test.echo", call_id="allowed"), _call("not.allowed"),
    )])
    agent = OrchestratorAgent(
        provider, ControlPlane(service, gate_fn=custom_gate), workflow,
        tool_provider=None if boundary == "empty" else tools,
        tool_runner=None if boundary in {"empty", "no-executor"} else tools,
        max_tool_rounds=0 if boundary == "zero-budget" else 1,
        report_builder=erase_report if boundary == "custom-report" else None,
    )
    session = await _start(service, workflow, autonomous=mode != "team")
    decision = await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.FAILED
    assert decision.kind is RuntimeDecisionKind.FAIL
    assert executed == [] and stored.effect_requests == {}
    assert len(provider.invocations) == 1
    assert gate_calls
    parent = stored.nodes["work"].latest_attempt()
    assert parent.admitted_outcome is not None and parent.committed_gate_result is not None
    assert gate_route(parent.committed_gate_result, stored.orchestration) is GateRoute.LEGALITY_FAILED
    origin = parent.admitted_outcome
    if mode == "team":
        child = next(iter(stored.durable_interactions.values())).turns[0]
        assert gate_route(child.committed_gate_result, stored.orchestration) is GateRoute.LEGALITY_FAILED
        origin = child.admitted_outcome
    assert origin is not None
    facts = origin.tool_permission_violations
    assert [fact.tool_name for fact in facts] == (
        ["test.echo", "not.allowed"] if boundary == "empty" else ["not.allowed"]
    )
    assert facts[-1].call_index == 1 and facts[-1].model_round_no == 0
    assert facts[-1].trace_id == origin.trace_id
    assert facts[-1].tool_call_id == "same-id"
    assert origin.tool_evidence == () and len(origin.model_invocations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "subagent", "team"])
async def test_prior_effects_survive_rejected_last_round_with_repeated_call_id(mode):
    executed = []
    tools = _echo_registry(executed)
    service = SessionService(InMemorySessionStore())
    provider = MockProvider(scripted=[
        _turn(_call("test.echo")),
        _turn(_call("test.echo", 2), _call("not.allowed", 3)),
    ])
    workflow = _workflow(mode)
    agent = OrchestratorAgent(provider, ControlPlane(service, gate_fn=_gate()), workflow,
                              tool_provider=tools, tool_runner=tools, max_tool_rounds=1)
    session = await _start(service, workflow, autonomous=False)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.FAILED
    assert executed == [1] and len(stored.effect_requests) == 1
    assert len(provider.invocations) == 2
    origin = stored.nodes["work"].latest_attempt().admitted_outcome
    if mode == "team":
        origin = next(iter(stored.durable_interactions.values())).turns[0].admitted_outcome
    assert len(origin.model_invocations) == 2
    assert len(origin.tool_evidence) == 1
    [fact] = origin.tool_permission_violations
    assert fact.model_round_no == 1 and fact.call_index == 1
    assert fact.tool_call_id == origin.tool_evidence[0].tool_call_id == "same-id"
    assert origin.tool_evidence[0].effect_request_id in stored.effect_requests


class _CrashAfterChildCommit(ControlPlane):
    crash = True
    error = RuntimeError("parent disappeared after child commit")

    async def record_execution_receipt(self, *args, **kwargs):
        result = await super().record_execution_receipt(*args, **kwargs)
        if self.crash:
            raise self.error
        return result

    async def consume_child_execution_outcome(self, *args, **kwargs):
        result = await super().consume_child_execution_outcome(*args, **kwargs)
        if self.crash:
            raise self.error
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["subagent", "team"])
@pytest.mark.parametrize("tamper", [None, "digest", "parent"])
async def test_child_legality_survives_parent_crash_without_reexecuting(mode, tamper):
    executed = []
    tools = _echo_registry(executed)
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _: None)
    control = _CrashAfterChildCommit(service, gate_fn=_gate())
    workflow = _workflow(mode)
    provider = MockProvider(scripted=[_turn(_call("not.allowed"))])
    agent = OrchestratorAgent(provider, control, workflow, tool_provider=tools, tool_runner=tools)
    session = await _start(service, workflow, autonomous=mode != "team")
    with pytest.raises(RuntimeError) as raised:
        await agent.run_session(session.id)
    assert raised.value is control.error
    before = await service.get_session(session.id)
    if mode == "subagent":
        actual = before.nodes["work"].latest_attempt()
        assert actual.episode_receipt.result.tool_permission_violations
        assert actual.admitted_outcome is None and before.durable_interactions == {}
        if tamper == "digest":
            actual.episode_receipt_digest = "sha256:" + "0" * 64
        elif tamper == "parent":
            actual.episode_receipt = actual.episode_receipt.model_copy(update={
                "trace": actual.episode_receipt.trace.model_copy(update={"execution_id": "another-task-attempt"})})
        if tamper is not None:
            await store.put(before)
        control.crash = False
        next_provider = MockProvider(scripted=[ScriptedTurn(content="must not run")])
        rebuilt = OrchestratorAgent(next_provider, control, workflow,
                                    tool_provider=tools, tool_runner=tools)
        if tamper is not None:
            untouched = (await service.get_session(session.id)).model_dump_json()
            with pytest.raises(RuntimeError):
                await rebuilt.run_session(session.id)
            assert (await service.get_session(session.id)).model_dump_json() == untouched
        else:
            await rebuilt.run_session(session.id)
            after = await service.get_session(session.id)
            assert after.status is SessionStatus.FAILED
            assert len(after.nodes["work"].attempts) == 1
            assert gate_route(after.nodes["work"].latest_attempt().committed_gate_result,
                              after.orchestration) is GateRoute.LEGALITY_FAILED
        assert next_provider.invocations == [] and executed == []
        return
    child = next(iter(before.durable_interactions.values())).turns[0]
    assert child.admitted_outcome is not None
    assert gate_route(child.committed_gate_result, before.orchestration) is GateRoute.LEGALITY_FAILED
    assert before.nodes["work"].latest_attempt().admitted_outcome is None
    if tamper is not None:
        child = child.model_copy(update=(
            {"admitted_outcome_digest": "sha256:" + "0" * 64}
            if tamper == "digest" else {"parent_execution_id": "another-task-attempt"}
        ))
        interaction = next(iter(before.durable_interactions.values()))
        before.durable_interactions[interaction.id] = interaction.model_copy(update={"turns": (child,)})
        await store.put(before)
    control.crash = False
    next_provider = MockProvider(scripted=[ScriptedTurn(content="must not run")])
    rebuilt = OrchestratorAgent(next_provider, control, workflow,
                                tool_provider=tools, tool_runner=tools)
    await rebuilt.run_session(session.id)
    after = await service.get_session(session.id)
    assert after.status is (SessionStatus.FAILED if tamper is None else SessionStatus.WAITING_GATE)
    assert next_provider.invocations == [] and executed == []
    assert next(iter(after.durable_interactions.values())).turns[0] == child
    assert gate_route(after.nodes["work"].latest_attempt().committed_gate_result,
                      after.orchestration) is (GateRoute.LEGALITY_FAILED if tamper is None else GateRoute.UNVERIFIABLE)


class _BypassGateComposition(ControlPlane):
    async def consume_execution_outcome(self, session_id, outcome):
        session = await self._service.get_session(session_id)
        forged = await _gate()(session, session.nodes[outcome.node_key], outcome)
        return await self._service.commit_execution_outcome(
            session_id, outcome, forged, expected_session_version=session.version,
        )

    async def consume_child_execution_outcome(self, session_id, *, interaction_id,
                                               turn_index, outcome, decision=None):
        session = await self._service.get_session(session_id)
        forged = await _gate()(session, session.nodes[outcome.node_key], outcome)
        return await self._service.commit_child_execution_outcome(
            session_id, interaction_id=interaction_id, turn_index=turn_index,
            outcome=outcome, gate_result=forged, expected_session_version=session.version,
            decision=decision,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "subagent"])
async def test_service_rejects_authorization_omitting_mandatory_permission_fact(mode):
    service = SessionService(InMemorySessionStore())
    workflow = _workflow(mode)
    tools = _echo_registry([])
    agent = OrchestratorAgent(
        MockProvider(scripted=[_turn(_call("not.allowed"))]),
        _BypassGateComposition(service), workflow, tool_provider=tools, tool_runner=tools,
    )
    session = await _start(service, workflow, autonomous=False)
    with pytest.raises(InvalidTransitionError, match="mandatory"):
        await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.nodes["work"].latest_attempt().admitted_outcome is None
    assert stored.effect_requests == {}


@pytest.mark.asyncio
async def test_custom_gate_runtime_error_is_not_rewritten_as_permission_failure():
    error = RuntimeError("custom evaluator unavailable")

    async def broken_gate(*args):
        raise error

    service = SessionService(InMemorySessionStore())
    workflow = _workflow("direct")
    tools = _echo_registry([])
    provider = MockProvider(scripted=[_turn(_call("not.allowed"))])
    agent = OrchestratorAgent(provider, ControlPlane(service, gate_fn=broken_gate), workflow,
                              tool_provider=tools, tool_runner=tools)
    session = await _start(service, workflow, autonomous=False)
    with pytest.raises(RuntimeError) as raised:
        await agent.run_session(session.id)
    assert raised.value is error
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.RUNNING
    assert stored.nodes["work"].latest_attempt().admitted_outcome is None
    assert len(provider.invocations) == 1 and stored.effect_requests == {}


@pytest.mark.asyncio
async def test_revised_node_does_not_inherit_another_task_child_violation():
    service = SessionService(InMemorySessionStore())
    control = _CrashAfterChildCommit(service, gate_fn=_gate())
    workflow = _workflow("subagent")
    tools = _echo_registry([])
    agent = OrchestratorAgent(MockProvider(scripted=[_turn(_call("not.allowed"))]),
                              control, workflow, tool_provider=tools, tool_runner=tools)
    session = await _start(service, workflow, autonomous=False)
    with pytest.raises(RuntimeError) as raised:
        await agent.run_session(session.id)
    assert raised.value is control.error
    before = await service.get_session(session.id)
    child = before.nodes["work"].latest_attempt()
    assert child.episode_receipt is not None and before.durable_interactions == {}
    revised = _workflow("direct")
    await service.apply_workflow_revision(session.id, WorkflowRevision(
        expected_base_digest=before.workflow_digest, revised_blueprint=revised,
        reason="replace delegation with a different task",
    ))
    provider = MockProvider(scripted=[ScriptedTurn(content="new task delivered")])
    rebuilt = OrchestratorAgent(provider, control, revised, tool_provider=tools, tool_runner=tools)
    await rebuilt.run_session(session.id)
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED and len(provider.invocations) == 1
    assert after.durable_interactions == {}
    assert after.nodes["work"].attempts[0].episode_receipt == child.episode_receipt
    first, second = after.nodes["work"].attempts
    assert first.node_spec_digest != second.node_spec_digest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["undeclared", "mixed", "empty"])
async def test_external_harness_cannot_bypass_bound_tool_permission(case):
    executed = []
    tools = _echo_registry(executed)

    async def secret(args, context):
        executed.append("secret")
        return ToolExecutionResult.ok({"secret": True})

    tools.register_function(name="test.secret", description="restricted",
                            input_schema={"type": "object"}, handler=secret)

    class ScopedTools:
        def tools_for(self, node_key):
            return [] if case == "empty" else [tool for tool in tools.specs_for() if tool.name == "test.echo"]

    class DirectCallbackHarness(HydraMindExecutionHarness):
        async def run_episode(self, request):
            # An external loop invokes the capability without the default loop's precheck.
            result = await self._invoke_model(request, list(request.messages), round_no=0)
            batch = await request.execute_tools(result.tool_calls, round_no=1)
            assert executed == [], "the scoped capability executed a denied batch"
            return ExecutionEpisodeResult(
                invocation=result, harness_id=self.name,
                model_invocations=(ModelInvocationEvidence(
                    trace_id=request.trace.trace_id, model_id=result.model_id,
                    input_tokens=result.usage.input_tokens, output_tokens=result.usage.output_tokens,
                ),),
                tool_permission_violations=batch.tool_permission_violations,
            )

    calls = (_call("test.secret"),)
    if case == "mixed":
        calls = (_call("test.echo", call_id="allowed"), *calls)
    provider = MockProvider(scripted=[_turn(*calls)])
    workflow = _workflow("direct")
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider, ControlPlane(service, gate_fn=_gate()), workflow,
        tool_provider=ScopedTools(), tool_runner=tools,
        execution_harness_factory=lambda deps: DirectCallbackHarness(provider=deps.provider),
    )
    session = await _start(service, workflow, autonomous=False)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.FAILED
    assert executed == [] and stored.effect_requests == {}
    assert len(provider.invocations) == 1
    attempt = stored.nodes["work"].latest_attempt()
    assert gate_route(attempt.committed_gate_result, stored.orchestration) is GateRoute.LEGALITY_FAILED
    assert [fact.tool_name for fact in attempt.admitted_outcome.tool_permission_violations] == ["test.secret"]
