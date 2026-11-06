"""Assignment occurrences isolate revised work while retaining crash recovery."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    EffectRequestError,
    ExecutionLeaseMode,
    GatePolicyMode,
    HumanDecision,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
)
from hydramind.gating import GateContract, GateRegistry
from hydramind.harness import StopReason, ToolCall
from hydramind.orchestration import (
    ExecutionPlan,
    GoalSpec,
    ModelGoalPlanner,
    OrchestratorAgent,
    PlanTaskSpec,
)
from hydramind.orchestration.agent_tools import (
    AgentToolExecutor,
    EffectRequestRedeliveryRef,
)
from hydramind.orchestration.goal_repair import returned_node_facts
from hydramind.testing import MockProvider, ScriptedTurn
from tests.gate_facts import FixedFactEvaluator
from tests.orchestration.test_tool_permission_facts import _CrashAfterChildCommit
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry

OLD_ACTOR = "old-child-assignment-901"
NEW_ACTOR = "new-child-assignment-902"
OLD_CONTENT = "old-child-content-907"
NEW_CONTENT = "new-child-content-908"


def _workflow(mode: str, role: str = OLD_ACTOR) -> WorkflowBlueprint:
    return WorkflowBlueprint(name="assignment-occurrence", nodes=(WorkflowNodeSpec(
        key="work", role=role, gate_policy=BUILTIN_NO_GATE_POLICY,
        config={"execution_mode": mode, "tools": []},
    ),))


def _registry() -> GateRegistry:
    return GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    )


async def _committed_child_before_parent_crash():
    service = SessionService(InMemorySessionStore())
    control = _CrashAfterChildCommit(service, gate_fn=_registry().to_gate_fn())
    provider = MockProvider(scripted=[ScriptedTurn(content=OLD_CONTENT)])
    agent = OrchestratorAgent(provider, control, _workflow("subagent"))
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    with pytest.raises(RuntimeError) as raised:
        await agent.run_session(session.id)
    assert raised.value is control.error
    stored = await service.get_session(session.id)
    interaction = next(iter(stored.durable_interactions.values()))
    assert interaction.turns[0].admitted_outcome is not None
    assert interaction.messages[0].content == OLD_CONTENT
    control.crash = False
    return service, control, stored, interaction


@pytest.mark.asyncio
async def test_legally_revised_assignment_can_still_execute_as_child() -> None:
    service, control, before, old_interaction = await _committed_child_before_parent_crash()
    revised = _workflow("subagent", NEW_ACTOR)
    await service.apply_workflow_revision(before.id, WorkflowRevision(
        expected_base_digest=before.workflow_digest, revised_blueprint=revised,
        reason="explicitly assign revised work to another child",
    ))
    provider = MockProvider(scripted=[ScriptedTurn(content=NEW_CONTENT)])
    rebuilt = OrchestratorAgent(provider, control, revised)
    await rebuilt.run_session(before.id)
    after = await service.get_session(before.id)
    assert after.status is SessionStatus.COMPLETED
    assert len(provider.invocations) == 1
    assert after.nodes["work"].latest_attempt().output == {"text": NEW_CONTENT}
    assert after.durable_interactions[old_interaction.id] == old_interaction
    assert len(after.durable_interactions) == 2
    fresh = next(i for i in after.durable_interactions.values() if i.id != old_interaction.id)
    assert fresh.messages[0].content == NEW_CONTENT


@pytest.mark.asyncio
async def test_revised_direct_result_does_not_mix_old_child_facts_in_main_input() -> None:
    service, control, before, old_interaction = await _committed_child_before_parent_crash()
    revised = _workflow("direct", NEW_ACTOR)
    await service.apply_workflow_revision(before.id, WorkflowRevision(
        expected_base_digest=before.workflow_digest, revised_blueprint=revised,
        reason="replace the old child assignment with direct work",
    ))
    provider = MockProvider(scripted=[ScriptedTurn(content=NEW_CONTENT)])
    await OrchestratorAgent(provider, control, revised).run_session(before.id)
    after = await service.get_session(before.id)
    assert after.durable_interactions[old_interaction.id] == old_interaction
    facts = returned_node_facts(after)
    goal = GoalSpec(objective="Interpret the current assignment's submitted result")
    plan = ExecutionPlan(name=revised.name, goal=goal, tasks=(PlanTaskSpec(
        key="work", role=NEW_ACTOR, execution_mode="direct",
    ),))
    main_provider = MockProvider(scripted=[ScriptedTurn(
        content='{"complete":true,"result_nodes":["work"]}',
    )])
    await ModelGoalPlanner(main_provider).revise_plan(goal, plan, node_facts=facts)
    actual_input = json.dumps([
        {"system": x["system"], "messages": [m.model_dump(mode="json") for m in x["messages"]]}
        for x in main_provider.invocations
    ])
    assert NEW_CONTENT in actual_input
    assert OLD_ACTOR not in actual_input
    assert facts[0].turn_facts == ()


@pytest.mark.asyncio
async def test_same_spec_admitted_redo_cannot_redeliver_old_successful_effect() -> None:
    calls = []
    tools = _echo_registry(calls)
    registry = GateRegistry(
        [FixedFactEvaluator(GateContract(ref="test.assignment.delivery"))],
        profile_ref="test.assignment.delivery-profile",
    )
    policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED, profile_ref=registry.profile.ref,
        profile_version=registry.profile.version, profile_digest=registry.profile.digest,
    )
    workflow = WorkflowBlueprint(name="redo-same-spec", nodes=(WorkflowNodeSpec(
        key="work", role="worker", gate_policy=policy,
    ),))
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(service, gate_fn=registry.to_gate_fn())
    call = ToolCall(id="original-call", name="test.echo", arguments={"value": 31})
    agent = OrchestratorAgent(
        MockProvider(scripted=[
            ScriptedTurn(tool_calls=(call,), stop_reason=StopReason.TOOL_USE),
            ScriptedTurn(content="delivered but deterministic check failed"),
        ]), control, workflow, tool_provider=tools, tool_runner=tools,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    stop = await agent.run_session(session.id)
    assert stop.gate is not None
    before = await service.get_session(session.id)
    old_attempt = before.nodes["work"].latest_attempt()
    request = next(iter(before.effect_requests.values()))
    assert calls == [31]
    assert request.status.value == "succeeded"
    await control.submit_decision(session.id, HumanDecision(
        decision_id="human-explicit-redo-909", gate_id=stop.gate.id,
        resolution=NodeResolution.REDO, actor="owner",
    ))
    current = await control.open_node_execution(
        session.id, "work", harness_id=old_attempt.harness_id,
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="trace-redone-work",
    )
    assert current.node_spec_digest == old_attempt.node_spec_digest

    async def emit(*args, **kwargs):
        pass

    executor = AgentToolExecutor(control=control, tool_runner=tools, emit_trace=emit)
    before_lookup = (await service.get_session(session.id)).model_dump(mode="json")
    with pytest.raises(EffectRequestError):
        await executor.execute_tool_round(
            session_id=session.id, node_key="work", execution_id=current.id,
            trace_id="trace-redone-work", tool_calls=(call,), round_no=1,
            agent_role="worker", tool_context=tools.context_for_node("work", "worker"),
            origin=None, effect_request_redeliveries=(EffectRequestRedeliveryRef(
                round_no=1, call_index=0, tool_call_id=call.id, request_id=request.request_id,
            ),),
        )
    assert (await service.get_session(session.id)).model_dump(mode="json") == before_lookup
    assert calls == [31]


@pytest.mark.asyncio
async def test_same_assignment_crash_reuses_child_without_changing_committed_source() -> None:
    service, control, before, old_interaction = await _committed_child_before_parent_crash()
    provider = MockProvider(scripted=[])
    await OrchestratorAgent(provider, control, before.workflow_blueprint).run_session(before.id)
    after = await service.get_session(before.id)
    assert after.status is SessionStatus.COMPLETED
    assert provider.invocations == []
    assert len(after.nodes["work"].attempts) == 2
    old, fresh = after.nodes["work"].attempts
    assert old.id != fresh.id
    assert old.assignment_id == fresh.assignment_id == after.nodes["work"].assignment_id
    retained = after.durable_interactions[old_interaction.id]
    assert retained.execution_id == old_interaction.execution_id == old.id
    assert retained.turns == old_interaction.turns
    assert retained.messages == old_interaction.messages
    assert retained.assignment_id == old.assignment_id


@pytest.mark.asyncio
async def test_formal_feedback_uses_selected_historical_attempt_after_task_rotates() -> None:
    service, control, before, old_interaction = await _committed_child_before_parent_crash()
    await OrchestratorAgent(MockProvider(scripted=[]), control, before.workflow_blueprint).run_session(before.id)
    completed = await service.get_session(before.id)
    old = completed.nodes["work"].latest_attempt()
    assert old is not None and old.assignment_id is not None
    revised = _workflow("direct", NEW_ACTOR)
    await service.apply_workflow_revision(before.id, WorkflowRevision(
        expected_base_digest=completed.workflow_digest, revised_blueprint=revised,
        reason="next assignment after the completed historical report",
    ))
    rotated = await service.get_session(before.id)
    assert rotated.nodes["work"].assignment_id != old.assignment_id
    facts = returned_node_facts(rotated)
    assert len(facts) == 1
    assert facts[0].assignment_id == old.assignment_id
    assert OLD_CONTENT in facts[0].output_summary
    assert facts[0].turn_facts[0].agent_id == OLD_ACTOR
    assert rotated.durable_interactions[old_interaction.id].turns == old_interaction.turns


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("id", "wrong-address-446"), ("session_id", "wrong-session-447"),
    ("node_key", "wrong-node-448"), ("assignment_id", "wrong-assignment-449"),
])
async def test_formal_feedback_rejects_corrupt_interaction_scope(field, value) -> None:
    service, control, before, old_interaction = await _committed_child_before_parent_crash()
    await OrchestratorAgent(MockProvider(scripted=[]), control, before.workflow_blueprint).run_session(before.id)
    completed = await service.get_session(before.id)
    completed.durable_interactions[old_interaction.id] = completed.durable_interactions[
        old_interaction.id
    ].model_copy(update={field: value})
    with pytest.raises(RuntimeError, match="feedback interaction assignment binding conflicts"):
        returned_node_facts(completed)


@pytest.mark.asyncio
async def test_legally_revised_child_does_not_inherit_old_permission_refusal() -> None:
    from tests.orchestration.test_tool_permission_facts import _call, _gate, _start, _turn
    from tests.orchestration.test_tool_permission_facts import _workflow as permission_workflow

    service = SessionService(InMemorySessionStore())
    control = _CrashAfterChildCommit(service, gate_fn=_gate())
    workflow = permission_workflow("subagent")
    calls = []
    tools = _echo_registry(calls)
    agent = OrchestratorAgent(MockProvider(scripted=[_turn(_call("not.allowed"))]),
                              control, workflow, tool_provider=tools, tool_runner=tools)
    session = await _start(service, workflow, autonomous=False)
    with pytest.raises(RuntimeError) as raised:
        await agent.run_session(session.id)
    assert raised.value is control.error
    before = await service.get_session(session.id)
    refused = next(iter(before.durable_interactions.values()))
    revised = workflow.model_copy(update={"nodes": (
        workflow.nodes[0].model_copy(update={"role": "new-authorized-child-450"}),
    )})
    await service.apply_workflow_revision(session.id, WorkflowRevision(
        expected_base_digest=before.workflow_digest, revised_blueprint=revised,
        reason="admit a distinct child assignment after prior child refusal",
    ))
    control.crash = False
    provider = MockProvider(scripted=[ScriptedTurn(content="new permitted child delivered-451")])
    await OrchestratorAgent(provider, control, revised, tool_provider=tools, tool_runner=tools).run_session(session.id)
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED
    assert len(provider.invocations) == 1 and calls == []
    assert after.durable_interactions[refused.id] == refused
    assert len(after.durable_interactions) == 2
    assert after.nodes["work"].attempts[0].assignment_id != after.nodes["work"].attempts[1].assignment_id


@pytest.mark.asyncio
async def test_foreign_parent_assignment_in_current_refusal_is_unverifiable_not_absent() -> None:
    from tests.orchestration.test_tool_permission_facts import _call, _gate, _start, _turn
    from tests.orchestration.test_tool_permission_facts import _workflow as permission_workflow

    store = InMemorySessionStore()
    service = SessionService(store)
    control = _CrashAfterChildCommit(service, gate_fn=_gate())
    workflow = permission_workflow("subagent")
    calls = []
    tools = _echo_registry(calls)
    agent = OrchestratorAgent(MockProvider(scripted=[_turn(_call("not.allowed"))]),
                              control, workflow, tool_provider=tools, tool_runner=tools)
    session = await _start(service, workflow, autonomous=False)
    with pytest.raises(RuntimeError):
        await agent.run_session(session.id)
    before = await service.get_session(session.id)
    before.nodes["work"].attempts[0].assignment_id = "foreign-task-452"
    await store.put(before)
    control.crash = False
    provider = MockProvider(scripted=[ScriptedTurn(content="must not execute-453")])
    await OrchestratorAgent(provider, control, workflow, tool_provider=tools, tool_runner=tools).run_session(session.id)
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.WAITING_GATE
    assert provider.invocations == [] and calls == []
    assert any(fact.reason_code == "child_legality_source_not_proven"
               for fact in after.nodes["work"].latest_attempt().committed_gate_result.evaluator_results)


@pytest.mark.asyncio
async def test_revised_child_result_does_not_mix_old_child_facts_in_main_input() -> None:
    service, control, before, old_interaction = await _committed_child_before_parent_crash()
    revised = _workflow("subagent", NEW_ACTOR)
    await service.apply_workflow_revision(before.id, WorkflowRevision(
        expected_base_digest=before.workflow_digest, revised_blueprint=revised,
        reason="new child assignment with independent formal feedback",
    ))
    provider = MockProvider(scripted=[ScriptedTurn(content=NEW_CONTENT)])
    await OrchestratorAgent(provider, control, revised).run_session(before.id)
    after = await service.get_session(before.id)
    facts = returned_node_facts(after)
    assert facts[0].assignment_id == after.nodes["work"].latest_attempt().assignment_id
    assert facts[0].assignment_id != old_interaction.assignment_id
    assert [turn.agent_id for turn in facts[0].turn_facts] == [NEW_ACTOR]
    goal = GoalSpec(objective="Interpret the revised child assignment result")
    plan = ExecutionPlan(name=revised.name, goal=goal, tasks=(PlanTaskSpec(
        key="work", role=NEW_ACTOR, execution_mode="subagent",
    ),))
    main_provider = MockProvider(scripted=[ScriptedTurn(content='{"complete":true,"result_nodes":["work"]}')])
    await ModelGoalPlanner(main_provider).revise_plan(goal, plan, node_facts=facts)
    actual_input = json.dumps([
        {"system": x["system"], "messages": [m.model_dump(mode="json") for m in x["messages"]]}
        for x in main_provider.invocations
    ])
    assert NEW_CONTENT in actual_input and NEW_ACTOR in actual_input
    assert OLD_CONTENT not in actual_input and OLD_ACTOR not in actual_input
