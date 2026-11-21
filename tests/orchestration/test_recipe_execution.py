"""User recipes execute through real Agent loops and durable main feedback."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    ControlPlane,
    DecisionActorKind,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    SqliteSessionStore,
    TaskContract,
    VerifierProofStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator
from hydramind.harness import MessageRole, StopReason, ToolCall, Usage
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    PlanTaskSpec,
    TaskContractVerifierRunner,
)
from hydramind.orchestration.execution_harness import HydraMindExecutionHarness
from hydramind.orchestration.goal_repair import returned_node_facts
from hydramind.orchestration.planning_contracts import validate_goal_workflow_proposal
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolContext, ToolExecutionResult, ToolRegistry
from tests.orchestration.test_turn_limit_ends_loop import _echo_registry


def _recipe(*, pipeline: bool) -> WorkflowBlueprint:
    return WorkflowBlueprint(name="declared-members", nodes=(
        WorkflowNodeSpec(
            key="research", role="recipe-researcher", gate_policy=BUILTIN_NO_GATE_POLICY,
            config={"execution_mode": "subagent", "tools": ["test.echo"]},
        ),
        WorkflowNodeSpec(
            key="write", role="recipe-writer", gate_policy=BUILTIN_NO_GATE_POLICY,
            requires=("research",) if pipeline else (),
            config={"execution_mode": "subagent", "tools": []},
        ),
    ))


def _selection(instance_id: str) -> str:
    return json.dumps({
        "name": "chosen-recipe-plan", "tasks": [],
        "recipe_instances": [{
            "recipe_name": "declared-members", "instance_id": instance_id,
            "entry_requires": {},
        }],
    })


def _agent(provider, store, tools):
    service = SessionService(store, goal_workflow_admission=validate_goal_workflow_proposal)
    control = ControlPlane(service, gate_fn=GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn())
    return GoalDrivenOrchestratorAgent(
        provider=provider, control=control, tool_provider=tools, tool_runner=tools,
        max_decision_rounds=5, decision_rounds_threshold=0, max_tool_rounds=3,
    )


def _tool_turn(call_id: str, value: int) -> ScriptedTurn:
    return ScriptedTurn(
        content="observe the declared tool", stop_reason=StopReason.TOOL_USE,
        tool_calls=(ToolCall(id=call_id, name="test.echo", arguments={"value": value}),),
        usage=Usage(input_tokens=11, output_tokens=3),
    )


def _messages(call) -> str:
    return json.dumps([message.model_dump(mode="json") for message in call["messages"]])


@pytest.mark.asyncio
@pytest.mark.parametrize("pipeline", [True, False], ids=["pipeline", "broadcast"])
async def test_recipe_child_tools_and_visibility_survive_sqlite_main_rebuild(tmp_path, pipeline):
    calls = []
    tools = _echo_registry(calls)
    path = tmp_path / "recipe-session.sqlite"
    store = SqliteSessionStore(path)
    worker_marker = "recipe-authoritative-worker-result-718"
    writer_marker = "recipe-authoritative-writer-result-719"
    first_provider = MockProvider(scripted=[
        ScriptedTurn(content=_selection("chosen")),
        _tool_turn("recipe-call-one", 41),
        _tool_turn("recipe-call-two", 42),
        ScriptedTurn(content=worker_marker, usage=Usage(input_tokens=13, output_tokens=5)),
        ScriptedTurn(content=writer_marker),
    ])
    first = _agent(first_provider, store, tools)
    session = await first.start_goal(GoalSpec(
        objective="Use the user's declared members and interpret their committed feedback",
        available_tools=("test.echo",), recipes=(_recipe(pipeline=pipeline),),
    ))
    member_driver = await first._agent_for_session(session.id)
    stopped = await member_driver.run_session(session.id)
    assert stopped.kind is RuntimeDecisionKind.READY_SET_EMPTY
    before = await store.get(session.id)
    assert before is not None and before.status is SessionStatus.RUNNING
    assert calls == [41, 42]
    assert before.decision_rounds_used == 1
    assert [call["role"] for call in first_provider.invocations] == [
        "planner", "recipe-researcher", "recipe-researcher", "recipe-researcher", "recipe-writer",
    ]
    for index, call_id, value in [(2, "recipe-call-one", 41), (3, "recipe-call-two", 42)]:
        assistant, tool = first_provider.invocations[index]["messages"][-2:]
        assert assistant.role is MessageRole.ASSISTANT and tool.role is MessageRole.TOOL
        assert assistant.tool_calls[0].id == tool.tool_results[0].tool_call_id == call_id
        observation = json.loads(tool.tool_results[0].content)
        assert observation["tool"] == "test.echo" and observation["success"] is True
        assert observation["result"] == {"echo": value}
    writer_input = _messages(first_provider.invocations[-1])
    assert (worker_marker in writer_input) is pipeline
    assert all(node.config["execution_mode"] == "subagent" for node in before.workflow_blueprint.nodes)
    assert before.runtime_format == "node-execution-1"
    assert all(len(node.attempts) == 1 and node.latest_attempt().episode_receipt is not None
               for node in before.nodes.values())
    research = before.nodes["chosen/research"].latest_attempt()
    child = research.admitted_outcome
    assert research.episode_receipt.trace.execution_id == research.id
    assert research.episode_receipt.trace.assignment_id == research.assignment_id
    assert child.source_receipt_digest == research.episode_receipt_digest
    assert child is not None and child.harness_id == HydraMindExecutionHarness.name
    assert [item.round_no for item in child.model_invocations] == [0, 1, 2]
    assert [item.tool_call_id for item in child.tool_evidence] == ["recipe-call-one", "recipe-call-two"]
    assert child.report.output == {"text": worker_marker}
    assert len(before.effect_requests) == 2
    assert all(request.status.value == "succeeded" for request in before.effect_requests.values())
    expected_facts = [fact.model_dump(mode="json") for fact in returned_node_facts(before)]
    assert {fact["node_key"] for fact in expected_facts} == {"chosen/research", "chosen/write"}
    assert worker_marker in json.dumps(expected_facts) and writer_marker in json.dumps(expected_facts)
    assert all(fact["assignment_id"] for fact in expected_facts)
    del first, member_driver, store

    reopened = SqliteSessionStore(path)
    restored = await reopened.get(session.id)
    assert restored is not None
    assert restored.recipe_instances == before.recipe_instances
    assert restored.runtime_format == before.runtime_format == "node-execution-1"
    assert restored.nodes == before.nodes
    assert restored.effect_requests == before.effect_requests
    main_provider = MockProvider(scripted=[ScriptedTurn(content=json.dumps({
        "complete": True, "result_nodes": ["chosen/research", "chosen/write"],
    }))])
    rebuilt = _agent(main_provider, reopened, tools)
    assert rebuilt._agents == {}
    result = await rebuilt.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    assert calls == [41, 42]
    assert len(main_provider.invocations) == 1
    assert main_provider.invocations[0]["role"] == "planner"
    main_input = json.loads(main_provider.invocations[0]["messages"][0].content)
    assert main_input["goal"] == before.goal
    assert main_input["node_facts"] == expected_facts
    after = await reopened.get(session.id)
    assert after is not None and after.status is SessionStatus.COMPLETED
    assert after.decision_rounds_used == 2
    assert [fact.actor_kind for fact in after.decisions] == [DecisionActorKind.ORCHESTRATOR] * 2
    assert after.recipe_instances == before.recipe_instances
    assert after.runtime_format == before.runtime_format == "node-execution-1"
    assert after.effect_requests == before.effect_requests
    assert all(len(node.attempts) == 1 for node in after.nodes.values())
    assert [node.latest_attempt().admitted_outcome for node in after.nodes.values()] == [
        node.latest_attempt().admitted_outcome for node in before.nodes.values()
    ]


@pytest.mark.asyncio
async def test_default_main_adds_declared_recipe_from_committed_member_feedback(tmp_path):
    calls = []
    tools = _echo_registry(calls)
    store = SqliteSessionStore(tmp_path / "recipe-revision.sqlite")
    first_result = "first-instance-committed-evidence-731"
    second_result = "second-instance-committed-evidence-732"
    provider = MockProvider(scripted=[
        ScriptedTurn(content=_selection("first")),
        ScriptedTurn(content="first research"),
        ScriptedTurn(content=first_result),
        ScriptedTurn(content=json.dumps({"add_recipe_instances": [{
            "recipe_name": "declared-members", "instance_id": "second",
            "entry_requires": {"research": ["first/write"]},
        }]})),
        ScriptedTurn(content="second research"),
        ScriptedTurn(content=second_result),
        ScriptedTurn(content=json.dumps({"complete": True, "result_nodes": ["second/write"]})),
    ])
    agent = _agent(provider, store, tools)
    session = await agent.start_goal(GoalSpec(
        objective="Choose declared instances from actual returned member facts",
        available_tools=("test.echo",), recipes=(_recipe(pipeline=True),),
    ))
    result = await agent.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    assert [call["role"] for call in provider.invocations] == [
        "planner", "recipe-researcher", "recipe-writer", "planner",
        "recipe-researcher", "recipe-writer", "planner",
    ]
    revise_input = json.loads(provider.invocations[3]["messages"][0].content)
    assert first_result in json.dumps(revise_input["node_facts"])
    assert second_result not in json.dumps(revise_input)
    complete_input = json.loads(provider.invocations[6]["messages"][0].content)
    assert second_result in json.dumps(complete_input["node_facts"])
    assert first_result in _messages(provider.invocations[4])
    after = await store.get(session.id)
    assert after is not None and after.status is SessionStatus.COMPLETED
    assert after.decision_rounds_used == 3
    assert [fact.kind.value for fact in after.decisions] == ["plan", "revise", "complete"]
    assert {binding.instance_id for binding in after.recipe_instances} == {"first", "second"}
    assert after.workflow_blueprint.node_spec("second/research").requires == ("first/write",)
    assert after.runtime_format == "node-execution-1"
    assert len(after.nodes) == 4
    assert all(node.latest_attempt().episode_receipt is not None for node in after.nodes.values())
    assert all(len(node.attempts) == 1 for node in after.nodes.values())
    assert calls == [] and after.effect_requests == {}


@pytest.mark.asyncio
async def test_expanded_recipe_leaf_keeps_its_actual_artifact_proof_and_tool_scope(tmp_path):
    calls = []

    async def deliver(args, context):
        del context
        calls.append(args["content"])
        (tmp_path / "report.txt").write_text(args["content"], encoding="utf-8")
        return ToolExecutionResult.ok({"path": "report.txt"})

    tools = ToolRegistry(default_context=ToolContext(dry_run=False))
    tools.register_function(
        name="test.deliver", description="deliver the declared report",
        input_schema={"type": "object", "properties": {"content": {"type": "string"}}},
        handler=deliver,
    )
    source = WorkflowBlueprint(name="declared-members", nodes=(PlanTaskSpec(
        key="deliver", role="recipe-deliverer", execution_mode="subagent",
        tools=("test.deliver",), contract=TaskContract(expected_artifacts=("report.txt",)),
    ).to_workflow_node(),))
    provider = MockProvider(scripted=[
        ScriptedTurn(content=_selection("verified")),
        ScriptedTurn(stop_reason=StopReason.TOOL_USE, tool_calls=(ToolCall(
            id="recipe-deliver-call", name="test.deliver", arguments={"content": "proof-owned-by-leaf-741"},
        ),)),
        ScriptedTurn(content="declared artifact delivered"),
        ScriptedTurn(content='{"complete":true,"result_nodes":["verified/deliver"]}'),
    ])
    store = SqliteSessionStore(tmp_path / "recipe-proof.sqlite")
    service = SessionService(store, goal_workflow_admission=validate_goal_workflow_proposal)
    control = ControlPlane(service, gate_fn=GateRegistry(
        (VerifierFeedbackEvaluator(),),
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn())
    agent = GoalDrivenOrchestratorAgent(
        provider=provider, control=control, tool_provider=tools, tool_runner=tools,
        verifier_runner=TaskContractVerifierRunner(tmp_path),
        max_decision_rounds=4, decision_rounds_threshold=0,
    )
    session = await agent.start_goal(GoalSpec(
        objective="Deliver the artifact owned by the explicitly declared recipe leaf",
        recipes=(source,), available_tools=("test.deliver",), expected_artifacts=("report.txt",),
    ))
    result = await agent.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED and after.decision_rounds_used == 2
    assert calls == ["proof-owned-by-leaf-741"]
    assert [tool.name for tool in provider.invocations[1]["tools"]] == ["test.deliver"]
    attempt = after.nodes["verified/deliver"].latest_attempt()
    assert attempt is not None and attempt.admitted_outcome is not None
    outcome = attempt.admitted_outcome
    assert outcome.harness_id == HydraMindExecutionHarness.name
    assert outcome.tool_permission_violations == ()
    assert outcome.verifier_evidence
    assert all(proof.proof_status is VerifierProofStatus.PROVEN for proof in outcome.verifier_evidence)
    assert all(
        (proof.session_id, proof.node_key, proof.execution_id, proof.trace_id)
        == (after.id, "verified/deliver", attempt.id, attempt.trace_id)
        for proof in outcome.verifier_evidence
    )
    main_input = json.loads(provider.invocations[-1]["messages"][0].content)
    [fact] = main_input["node_facts"]
    assert fact["node_key"] == "verified/deliver"
    assert fact["assignment_id"] == attempt.assignment_id
    assert fact["failed_verifiers"] == []
    assert len(after.effect_requests) == 1
    request = next(iter(after.effect_requests.values()))
    assert request.status.value == "succeeded" and request.assignment_id == attempt.assignment_id
