"""Recipe protection constrains main revisions without changing human stop rights."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_REQUIRED_GATE_POLICY,
    ControlPlane,
    DecisionActorKind,
    DecisionRefusedError,
    ExecutionLeaseMode,
    GateRoute,
    HumanDecision,
    InMemorySessionStore,
    NodeResolution,
    NodeStatus,
    OrchestratorDecision,
    RuntimeDecisionKind,
    SessionOrchestration,
    SessionStatus,
    TaskContract,
    VerifierProofStatus,
    WorkflowBlueprint,
)
from hydramind.control.gate_contracts import canonical_contract_digest
from hydramind.control.gate_routes import failed_delivery_checks
from hydramind.gating import GateRegistry
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    OrchestratorAgent,
    PlanDelta,
    PlanTaskSpec,
    TaskContractVerifierRunner,
)
from hydramind.orchestration.execution_harness import HydraMindExecutionHarness
from hydramind.orchestration.planning_contracts import recover_goal_execution_plan
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import goal_session_service, verifier_gate_fn


def _source(*, pipeline=True):
    return WorkflowBlueprint(name="protected-pair", nodes=(
        PlanTaskSpec(
            key="work", role="recipe-worker", execution_mode="subagent",
            contract=TaskContract(expected_artifacts=("not-delivered.txt",)),
        ).to_workflow_node(),
        PlanTaskSpec(
            key="peer", role="recipe-peer", execution_mode="subagent",
            requires=("work",) if pipeline else (),
        ).to_workflow_node(),
    ))


def _initial():
    return json.dumps({
        "name": "recipe-resolution", "tasks": [],
        "recipe_instances": [{"recipe_name": "protected-pair", "instance_id": "pack"}],
    })


def _assemble(tmp_path, turns, *, pipeline=True, gate_fn=None):
    service = goal_session_service(InMemorySessionStore())
    control = ControlPlane(service, gate_fn=gate_fn or verifier_gate_fn())
    provider = MockProvider(scripted=turns)
    agent = GoalDrivenOrchestratorAgent(
        provider=provider, control=control, verifier_runner=TaskContractVerifierRunner(tmp_path),
        max_decision_rounds=5, decision_rounds_threshold=0,
    )
    goal = GoalSpec(objective="Run the user's protected recipe", recipes=(_source(pipeline=pipeline),))
    return service, control, provider, agent, goal


async def _halted(tmp_path, *, other_active=False, gate_fn=None):
    service, control, provider, agent, goal = _assemble(tmp_path, [
        ScriptedTurn(content=_initial()), ScriptedTurn(content="actual worker omitted the artifact"),
    ], pipeline=not other_active, gate_fn=gate_fn)
    session = await agent.start_goal(goal)
    if other_active:
        from hydramind.mas import AgentSpec
        peer_role = session.workflow_blueprint.node_spec("pack/peer").role
        await control.open_node_execution(
            session.id, "pack/peer", harness_id=HydraMindExecutionHarness.name,
            lease_mode=ExecutionLeaseMode.LEASED, trace_id="other-active-recipe-member",
            lease_owner="other-active-host", request_payload={
                "agent": AgentSpec(id=peer_role, role=peer_role, instructions="peer work").model_dump(mode="json"),
                "messages": [{"role": "user", "content": "work", "name": peer_role}],
                "model_role": peer_role, "model_hint": "balanced", "max_tokens": None, "tools": [],
            },
        )
    driver = await agent._agent_for_session(session.id)
    stopped = await driver.run_session(session.id)
    assert stopped.kind is RuntimeDecisionKind.AWAIT_GATE and stopped.gate is not None
    before = await service.get_session(session.id)
    outcome = before.nodes["pack/work"].latest_attempt().admitted_outcome
    assert outcome is not None and outcome.harness_id == HydraMindExecutionHarness.name
    assert any(proof.proof_status is VerifierProofStatus.FAILED for proof in outcome.verifier_evidence)
    assert len(provider.invocations) == 2
    return service, control, provider, agent, stopped, before


async def _decision(service, sid, gate, resolution, *, revision=None, cancel=(), accepted=()):
    reserved = await service.reserve_decision_round(sid)
    return OrchestratorDecision(
        round=reserved.decision_rounds_used, trigger="acceptance_failed",
        expected_base_digest=reserved.workflow_digest,
        delta_digest=canonical_contract_digest({
            "resolution": resolution.value, "cancel": cancel,
            "revision": revision.model_dump(mode="json") if revision else None,
        }),
        gate_id=gate.id, resolution=resolution, revision=revision,
        cancel_recipe_instances=cancel, accepted_checks=accepted,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("with_revision", [False, True], ids=["no-revision", "unchanged-revision"])
async def test_main_redo_cannot_restart_recipe_member_through_a_resolution(tmp_path, with_revision):
    service, _, provider, _, stopped, before = await _halted(tmp_path)
    assert stopped.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    revision = recover_goal_execution_plan(before).to_goal_workflow_proposal() if with_revision else None
    decision = await _decision(service, before.id, stopped.gate, NodeResolution.REDO, revision=revision)
    reserved = await service.get_session(before.id)
    with pytest.raises(DecisionRefusedError, match="recipe"):
        await service.commit_orchestrator_decision(before.id, decision)
    assert await service.get_session(before.id) == reserved
    assert reserved.decision_rounds_used == before.decision_rounds_used + 1
    assert reserved.nodes["pack/work"] == before.nodes["pack/work"]
    assert reserved.recipe_instances == before.recipe_instances
    assert len(provider.invocations) == 2


@pytest.mark.asyncio
async def test_actual_main_can_replace_stopped_member_by_explicitly_cancelling_whole_recipe(tmp_path):
    service, _, provider, agent, goal = _assemble(tmp_path, [
        ScriptedTurn(content=_initial()),
        ScriptedTurn(content="actual worker omitted the artifact"),
        ScriptedTurn(content=json.dumps({
            "resolution": "replace", "cancel_recipe_instances": ["pack"],
            "add_tasks": [{"key": "replacement", "role": "replacement-worker", "execution_mode": "direct"}],
        })),
        ScriptedTurn(content="replacement completed"),
        ScriptedTurn(content='{"complete":true,"result_nodes":["replacement"]}'),
    ])
    session = await agent.start_goal(goal)
    result = await agent.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED and after.decision_rounds_used == 3
    assert after.recipe_instances == ()
    assert tuple(node.key for node in after.workflow_blueprint.nodes) == ("replacement",)
    assert after.nodes["pack/work"].status is NodeStatus.STALE
    assert after.nodes["pack/peer"].status is NodeStatus.STALE
    assert len(after.nodes["pack/work"].attempts) == 1
    assert after.nodes["pack/peer"].attempts == []
    old_attempt = after.nodes["pack/work"].latest_attempt()
    assert any(proof.proof_status is VerifierProofStatus.FAILED
               for proof in old_attempt.admitted_outcome.verifier_evidence)
    assert old_attempt.committed_gate_result == after.nodes["pack/work"].gates[0].result
    assert after.runtime_format == "node-execution-1"
    assert old_attempt.episode_receipt is not None
    assert old_attempt.admitted_outcome.source_receipt_digest == old_attempt.episode_receipt_digest
    assert len(after.decisions) == 3
    replacement = after.decisions[1]
    assert replacement.actor_kind is DecisionActorKind.ORCHESTRATOR
    assert replacement.resolution is NodeResolution.REPLACE
    assert replacement.cancel_recipe_instances == ("pack",)
    assert replacement.node_key == "pack/work"
    assert [call["role"] for call in provider.invocations] == [
        "planner", "recipe-worker", "planner", "replacement-worker", "planner",
    ]
    main_input = json.loads(provider.invocations[2]["messages"][0].content)
    assert "actual worker omitted the artifact" in json.dumps(main_input["node_facts"])


@pytest.mark.asyncio
@pytest.mark.parametrize("attack", ["missing-cancel", "partial-cancel"])
async def test_main_replace_cannot_disguise_missing_or_partial_recipe_cancellation(tmp_path, attack):
    service, _, _, _, stopped, before = await _halted(tmp_path)
    plan = recover_goal_execution_plan(before)
    proposal = plan.apply_delta(PlanDelta(
        cancel_recipe_instances=("pack",), add_tasks=(PlanTaskSpec(key="replacement"),),
    )).to_goal_workflow_proposal()
    cancel = () if attack == "missing-cancel" else ("pack",)
    if attack == "partial-cancel":
        proposal = proposal.model_copy(update={"blueprint": proposal.blueprint.model_copy(update={
            "nodes": (*proposal.blueprint.nodes, before.workflow_blueprint.node_spec("pack/peer")),
        })})
    decision = await _decision(
        service, before.id, stopped.gate, NodeResolution.REPLACE, revision=proposal, cancel=cancel,
    )
    reserved = await service.get_session(before.id)
    with pytest.raises(DecisionRefusedError):
        await service.commit_orchestrator_decision(before.id, decision)
    assert await service.get_session(before.id) == reserved


@pytest.mark.asyncio
async def test_main_replace_cannot_cancel_another_running_member_of_the_recipe(tmp_path):
    service, _, _, _, stopped, before = await _halted(tmp_path, other_active=True)
    assert before.nodes["pack/peer"].status is NodeStatus.RUNNING
    peer = before.nodes["pack/peer"].latest_attempt()
    proposal = recover_goal_execution_plan(before).apply_delta(PlanDelta(
        cancel_recipe_instances=("pack",), add_tasks=(PlanTaskSpec(key="replacement"),),
    )).to_goal_workflow_proposal()
    decision = await _decision(
        service, before.id, stopped.gate, NodeResolution.REPLACE, revision=proposal, cancel=("pack",),
    )
    reserved = await service.get_session(before.id)
    with pytest.raises(DecisionRefusedError, match="active"):
        await service.commit_orchestrator_decision(before.id, decision)
    assert await service.get_session(before.id) == reserved
    assert reserved.nodes["pack/peer"].latest_attempt() == peer


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", [NodeResolution.ACCEPT, NodeResolution.FAIL_SESSION])
async def test_recipe_membership_does_not_forbid_main_legal_accept_or_fail(tmp_path, resolution):
    service, _, _, _, stopped, before = await _halted(tmp_path)
    accepted = failed_delivery_checks(stopped.gate.result) if resolution is NodeResolution.ACCEPT else ()
    decision = await _decision(service, before.id, stopped.gate, resolution, accepted=accepted)
    after = await service.commit_orchestrator_decision(before.id, decision)
    assert after.recipe_instances == before.recipe_instances
    assert after.workflow_blueprint == before.workflow_blueprint
    assert after.nodes["pack/work"].assignment_id == before.nodes["pack/work"].assignment_id
    assert after.nodes["pack/work"].latest_attempt().admitted_outcome == before.nodes["pack/work"].latest_attempt().admitted_outcome
    assert after.nodes["pack/work"].status is (
        NodeStatus.COMPLETED if resolution is NodeResolution.ACCEPT else NodeStatus.FAILED
    )
    assert after.status is (SessionStatus.RUNNING if resolution is NodeResolution.ACCEPT else SessionStatus.FAILED)


@pytest.mark.asyncio
async def test_recipe_protection_keeps_human_redo_on_actual_unverifiable_stop(tmp_path):
    incomplete_gate = GateRegistry(
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()
    service, control, _, _, stopped, before = await _halted(tmp_path, gate_fn=incomplete_gate)
    assert stopped.gate_route is GateRoute.UNVERIFIABLE
    result = await control.submit_decision(before.id, HumanDecision(
        decision_id="recipe-human-r2-redo", gate_id=stopped.gate.id,
        resolution=NodeResolution.REDO, actor="owner",
    ))
    assert result.kind is RuntimeDecisionKind.CONTINUE
    after = await service.get_session(before.id)
    assert after.recipe_instances == before.recipe_instances
    assert after.nodes["pack/work"].status is NodeStatus.QUEUED
    assert after.nodes["pack/work"].assignment_id != before.nodes["pack/work"].assignment_id
    assert after.decision_rounds_used == before.decision_rounds_used == 1
    assert after.decisions[-1].actor_kind is DecisionActorKind.HUMAN
    assert after.decisions[-1].round is None
    assert after.nodes["pack/work"].latest_attempt().admitted_outcome == before.nodes["pack/work"].latest_attempt().admitted_outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", [NodeResolution.REDO, NodeResolution.ACCEPT])
async def test_declared_recipe_keeps_human_r4_redo_and_legal_accept(tmp_path, resolution):
    service = goal_session_service(InMemorySessionStore())
    control = ControlPlane(service, gate_fn=verifier_gate_fn())
    provider = MockProvider(scripted=[ScriptedTurn(content="actual declared worker omitted the artifact")])
    agent = OrchestratorAgent(
        provider=provider, control=control, workflow=_source(),
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    stopped = await agent.run_session(session.id)
    assert stopped.gate_route is GateRoute.DELIVERY_FAILED_DECLARED and stopped.gate is not None
    before = await service.get_session(session.id)
    accepted = failed_delivery_checks(stopped.gate.result) if resolution is NodeResolution.ACCEPT else ()
    await control.submit_decision(session.id, HumanDecision(
        decision_id=f"recipe-human-r4-{resolution.value}", gate_id=stopped.gate.id,
        resolution=resolution, accepted_checks=accepted, actor="owner",
    ))
    after = await service.get_session(session.id)
    assert after.workflow_blueprint == before.workflow_blueprint
    assert after.decision_rounds_used == before.decision_rounds_used == 0
    assert after.decisions[-1].actor_kind is DecisionActorKind.HUMAN
    assert after.nodes["work"].status is (
        NodeStatus.COMPLETED if resolution is NodeResolution.ACCEPT else NodeStatus.QUEUED
    )
    assert after.nodes["work"].latest_attempt().admitted_outcome == before.nodes["work"].latest_attempt().admitted_outcome
    assert len(provider.invocations) == 1
