"""Recipe definitions and admitted instances cannot be rewritten by a main revision."""

from __future__ import annotations

import json

import pytest

from hydramind.control import (
    ControlPlane,
    DecisionRefusedError,
    ExecutionLeaseMode,
    GoalWorkflowProposal,
    InMemorySessionStore,
    OrchestratorDecision,
    RuntimeSession,
    SessionOrchestration,
    SqliteSessionStore,
    WorkflowBlueprint,
)
from hydramind.control.gate_contracts import canonical_contract_digest
from hydramind.orchestration.planning_contracts import (
    PlanDelta,
    PlanRecipeInstance,
    PlanTaskSpec,
    recover_goal_execution_plan,
)
from hydramind.orchestration.planning_payloads import execution_plan_from_payload
from tests.goal_control import goal_execution_profile, goal_session_service
from tests.orchestration.test_recipe_planning import _goal


def _proposal():
    source = WorkflowBlueprint(name="recipe", nodes=(PlanTaskSpec(key="work").to_workflow_node(),))
    blueprint = WorkflowBlueprint(name="plan", nodes=(PlanTaskSpec(key="pack/work").to_workflow_node(),))
    return GoalWorkflowProposal.model_validate_json(json.dumps({
        "goal": {"objective": "run declared recipe", "recipes": [source.model_dump(mode="json")]},
        "blueprint": blueprint.model_dump(mode="json"),
        "recipe_instances": [{"recipe_name": "recipe", "instance_id": "pack", "node_keys": ["pack/work"], "entry_keys": ["pack/work"], "exit_keys": ["pack/work"]}],
    }))


@pytest.mark.asyncio
@pytest.mark.parametrize("attack", ["drop_binding", "rewrite_internal", "remove_without_cancel"])
async def test_direct_control_recipe_revision_cannot_drop_old_protection(attack):
    service = goal_session_service(InMemorySessionStore())
    original = _proposal()
    session = await service.create_goal_session(original, orchestration=SessionOrchestration.AUTONOMOUS, effective_execution_profile=goal_execution_profile())
    await service.mark_session_running(session.id)
    reserved = await service.reserve_decision_round(session.id)
    payload = original.model_dump(mode="json")
    if attack == "drop_binding":
        payload["recipe_instances"] = []
    elif attack == "rewrite_internal":
        payload["blueprint"]["nodes"][0]["description"] = "agent substituted its own task"
    else:
        payload["recipe_instances"] = []
        payload["blueprint"]["nodes"] = []
    decision = OrchestratorDecision.model_validate_json(json.dumps({
        "round": reserved.decision_rounds_used, "trigger": "ready_set_empty",
        "expected_base_digest": reserved.workflow_digest,
        "delta_digest": canonical_contract_digest({"attack": attack}),
        "revision": payload,
    }))
    before = (await service.get_session(session.id)).model_dump_json()
    with pytest.raises(DecisionRefusedError):
        await service.commit_orchestrator_decision(session.id, decision)
    assert (await service.get_session(session.id)).model_dump_json() == before




def _plan(*, pipeline=True, upstream=False):
    return execution_plan_from_payload({"name": "protected", "tasks": [
        {"key": "up", "role": "executor", "execution_mode": "direct", "tools": []}],
        "recipe_instances": [{"recipe_name": "pair", "instance_id": "pack",
                              "entry_requires": {"read": ["up"]} if upstream else {}}]}, _goal(pipeline=pipeline))


async def _session(plan, *, store=None):
    service = goal_session_service(store or InMemorySessionStore())
    session = await service.create_goal_session(plan.to_goal_workflow_proposal(), orchestration=SessionOrchestration.AUTONOMOUS,
                                                effective_execution_profile=goal_execution_profile())
    await service.mark_session_running(session.id)
    return service, session.id


async def _decision(service, session_id, proposal, *, cancel=()):
    session = await service.reserve_decision_round(session_id)
    return OrchestratorDecision(round=session.decision_rounds_used, trigger="ready_set_empty",
                                expected_base_digest=session.workflow_digest,
                                delta_digest=canonical_contract_digest({"revision": proposal.model_dump(mode="json"), "cancel": cancel}),
                                revision=proposal, cancel_recipe_instances=cancel)


async def _started(service, session_id, key="pack/read", *, abort=True):
    from hydramind.mas import AgentSpec
    session = await service.get_session(session_id)
    spec = session.workflow_blueprint.node_spec(key)
    request = {
        "agent": AgentSpec(id=spec.role, role=spec.role, instructions="recipe work").model_dump(mode="json"),
        "messages": [{"role": "user", "content": "work", "name": spec.role}],
        "model_role": spec.role, "model_hint": "balanced", "max_tokens": None, "tools": [],
    }
    attempt = await ControlPlane(service).open_node_execution(
        session_id, key, harness_id="recipe-test", lease_mode=ExecutionLeaseMode.LEASED,
        request_payload=request, lease_owner="recipe-test-host", trace_id=f"recipe-{key}",
    )
    if abort:
        await service.abort_node_execution(session_id, attempt.id, lease_token=attempt.lease_token,
                                          reason="same-task crash")
    return attempt


@pytest.mark.asyncio
@pytest.mark.parametrize("attack", ["contract", "internal_edge", "member_remove", "new_namespace_member", "binding_forgery", "entry_delete", "nonexit_output"])
async def test_direct_control_protects_source_membership_and_boundary_edges(attack):
    plan = _plan(upstream=True)
    service, sid = await _session(plan)
    proposal = plan.to_goal_workflow_proposal()
    nodes = list(proposal.blueprint.nodes)
    bindings = proposal.recipe_instances
    if attack == "contract":
        nodes[1] = nodes[1].model_copy(update={"config": {**nodes[1].config, "tools": []}})
    elif attack == "internal_edge":
        nodes[2] = nodes[2].model_copy(update={"requires": ("up",)})
    elif attack == "member_remove":
        nodes.pop()
    elif attack == "new_namespace_member":
        nodes.append(PlanTaskSpec(key="pack/extra").to_workflow_node())
    elif attack == "binding_forgery":
        bindings = (bindings[0].model_copy(update={"recipe_name": "other"}),)
    elif attack == "entry_delete":
        nodes[1] = nodes[1].model_copy(update={"requires": ()})
    else:
        nodes.append(PlanTaskSpec(key="consumer", requires=("pack/read",)).to_workflow_node())
    forged = proposal.model_copy(update={"blueprint": proposal.blueprint.model_copy(update={"nodes": tuple(nodes)}), "recipe_instances": bindings})
    decision = await _decision(service, sid, forged)
    before = (await service.get_session(sid)).model_dump_json()
    with pytest.raises(DecisionRefusedError):
        await service.commit_orchestrator_decision(sid, decision)
    assert (await service.get_session(sid)).model_dump_json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["entry_input", "upstream_spec"])
@pytest.mark.parametrize("started", [False, True])
async def test_actual_recipe_invalidation_rejects_replay_but_preserves_unstarted_task(change, started):
    plan = _plan(upstream=change == "upstream_spec")
    service, sid = await _session(plan)
    if started:
        await _started(service, sid)
    proposal = plan.to_goal_workflow_proposal()
    nodes = list(proposal.blueprint.nodes)
    if change == "entry_input":
        nodes[1] = nodes[1].model_copy(update={"requires": ("up",)})
    else:
        nodes[0] = nodes[0].model_copy(update={"description": "changed external source"})
    revision = proposal.model_copy(update={"blueprint": proposal.blueprint.model_copy(update={"nodes": tuple(nodes)})})
    decision = await _decision(service, sid, revision)
    before = await service.get_session(sid)
    if started:
        with pytest.raises(DecisionRefusedError, match="already-started"):
            await service.commit_orchestrator_decision(sid, decision)
        assert await service.get_session(sid) == before
    else:
        after = await service.commit_orchestrator_decision(sid, decision)
        for key in ("pack/read", "pack/write"):
            assert after.nodes[key] == before.nodes[key]
        history = after.metadata["workflow_revisions"][-1]
        assert not set(history["requeued_node_keys"]) & {"pack/read", "pack/write"}
        assert after.workflow_blueprint == revision.blueprint


@pytest.mark.asyncio
async def test_started_recipe_can_expose_exit_without_restarting_members():
    plan = _plan()
    service, sid = await _session(plan)
    await _started(service, sid)
    proposal = plan.apply_delta(PlanDelta(add_tasks=(PlanTaskSpec(key="consumer", requires=("pack/write",)),))).to_goal_workflow_proposal()
    decision = await _decision(service, sid, proposal)
    before = await service.get_session(sid)
    after = await service.commit_orchestrator_decision(sid, decision)
    assert after.nodes["pack/read"] == before.nodes["pack/read"]
    assert after.nodes["pack/write"] == before.nodes["pack/write"]
    assert after.workflow_blueprint.node_spec("consumer").requires == ("pack/write",)


@pytest.mark.asyncio
@pytest.mark.parametrize("attack", ["no_explicit_cancel", "partial_cancel", "unknown_cancel", "cancel_extra", "active_member"])
async def test_whole_recipe_cancellation_is_explicit_and_preserves_active_ownership(attack):
    plan = _plan()
    service, sid = await _session(plan)
    if attack == "active_member":
        await _started(service, sid, abort=False)
    proposal = plan.apply_delta(PlanDelta(cancel_recipe_instances=("pack",))).to_goal_workflow_proposal()
    cancel = ("pack",)
    if attack == "no_explicit_cancel":
        cancel = ()
    elif attack == "partial_cancel":
        proposal = proposal.model_copy(update={"blueprint": proposal.blueprint.model_copy(update={
            "nodes": (*proposal.blueprint.nodes, plan.to_blueprint().node_spec("pack/read"))})})
    elif attack == "unknown_cancel":
        cancel = ("other",)
    elif attack == "cancel_extra":
        proposal = proposal.model_copy(update={"blueprint": proposal.blueprint.model_copy(update={
            "nodes": (*proposal.blueprint.nodes, PlanTaskSpec(key="pack/extra").to_workflow_node())})})
    decision = await _decision(service, sid, proposal, cancel=cancel)
    before = (await service.get_session(sid)).model_dump_json()
    with pytest.raises(DecisionRefusedError):
        await service.commit_orchestrator_decision(sid, decision)
    assert (await service.get_session(sid)).model_dump_json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("reuse", ["new_instance", "ordinary_task", "old_key"])
async def test_cancel_preserves_history_and_rejects_namespace_reuse_after_sqlite_rebuild(tmp_path, reuse):
    path = tmp_path / "recipes.db"
    plan = _plan()
    service, sid = await _session(plan, store=SqliteSessionStore(path))
    attempt = await _started(service, sid)
    cancelled = plan.apply_delta(PlanDelta(cancel_recipe_instances=("pack",)))
    decision = await _decision(service, sid, cancelled.to_goal_workflow_proposal(), cancel=("pack",))
    after = await service.commit_orchestrator_decision(sid, decision)
    assert after.recipe_instances == ()
    assert after.decisions[-1].cancel_recipe_instances == ("pack",)
    assert after.nodes["pack/read"].attempts[-1] == (await service.get_session(sid)).nodes["pack/read"].attempts[-1]
    assert after.nodes["pack/read"].attempts[-1].id == attempt.id
    reopened = goal_session_service(SqliteSessionStore(path))
    restored = await reopened.get_session(sid)
    recovered = recover_goal_execution_plan(restored)
    assert recovered.recipe_instances == ()
    if reuse == "new_instance":
        replacement = recovered.apply_delta(PlanDelta(add_recipe_instances=(PlanRecipeInstance(recipe_name="pair", instance_id="pack"),)))
    else:
        replacement = recovered.apply_delta(PlanDelta(add_tasks=(PlanTaskSpec(key="pack/extra" if reuse == "ordinary_task" else "pack/read"),)))
    forbidden = await _decision(reopened, sid, replacement.to_goal_workflow_proposal())
    before = (await reopened.get_session(sid)).model_dump_json()
    with pytest.raises(DecisionRefusedError, match="namespace"):
        await reopened.commit_orchestrator_decision(sid, forbidden)
    assert (await reopened.get_session(sid)).model_dump_json() == before
    assert RuntimeSession.model_validate_json(before) == await reopened.get_session(sid)


@pytest.mark.asyncio
async def test_recipe_and_decision_share_one_put_and_storage_error_is_not_a_refusal():
    class ObservedStore(InMemorySessionStore):
        def __init__(self):
            super().__init__()
            self.observed = []
            self.fail_next = False

        async def put(self, session):
            self.observed.append(session.model_copy(deep=True))
            if self.fail_next:
                self.fail_next = False
                raise OSError("recipe storage unavailable")
            await super().put(session)

    store = ObservedStore()
    plan = _plan()
    service, sid = await _session(plan, store=store)
    initial = store.observed[0]
    assert initial.recipe_instances == plan.recipe_instances
    assert len(initial.decisions) == 1
    assert initial.workflow_blueprint == plan.to_blueprint()
    new = plan.apply_delta(PlanDelta(add_recipe_instances=(PlanRecipeInstance(recipe_name="pair", instance_id="next"),)))
    decision = await _decision(service, sid, new.to_goal_workflow_proposal())
    before = (await service.get_session(sid)).model_dump_json()
    prior_writes = len(store.observed)
    store.fail_next = True
    with pytest.raises(OSError, match="storage unavailable"):
        await service.commit_orchestrator_decision(sid, decision)
    assert len(store.observed) == prior_writes + 1
    attempted = store.observed[-1]
    assert attempted.recipe_instances == new.recipe_instances
    assert attempted.decisions[-1].round == decision.round
    assert attempted.workflow_blueprint == new.to_blueprint()
    assert (await service.get_session(sid)).model_dump_json() == before
    after = await service.commit_orchestrator_decision(sid, decision)
    assert after.recipe_instances == new.recipe_instances
    assert after.version == RuntimeSession.model_validate_json(before).version + 1
