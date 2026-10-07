"""Goal session plan-state boundary tests."""

from __future__ import annotations

import pytest

from hydramind.control import (
    ControlPlane,
    GoalArtifactQualityContract,
    InMemorySessionStore,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    SemanticRubric,
    SemanticRubricCheck,
    SessionService,
    TaskContract,
    WorkflowNodeSpec,
    WorkflowRevision,
)
from hydramind.control.states import SessionOrchestration
from hydramind.orchestration.goal_session_state import GoalSessionState
from hydramind.orchestration.planning import (
    ExecutionPlan,
    GoalSpec,
    PlanDelta,
    PlanTaskSpec,
)
from tests.goal_control import goal_execution_profile, goal_session_service


def test_goal_session_metadata_rejects_runtime_overrides() -> None:
    state = GoalSessionState(
        ControlPlane(SessionService(InMemorySessionStore()))
    )
    plan = ExecutionPlan(
        name="goal-example",
        goal=GoalSpec(objective="Do work"),
        tasks=(PlanTaskSpec(key="work", role="writer"),),
    )

    with pytest.raises(ValueError, match="reserved"):
        state.session_metadata(
            plan,
            metadata={"runtime_overrides": {"memory_store_kind": "sqlite"}},
        )

    metadata = state.session_metadata(plan, metadata={"request_id": "req-1"})
    assert metadata == {"request_id": "req-1"}


@pytest.mark.parametrize(
    "reserved_key", ["goal", "execution_plan", "goal_plan_annotations"]
)
def test_goal_session_metadata_rejects_reserved_projection_override(
    reserved_key: str,
) -> None:
    state = GoalSessionState(ControlPlane(SessionService(InMemorySessionStore())))
    plan = ExecutionPlan(
        name="goal-example",
        goal=GoalSpec(objective="Do work"),
        tasks=(PlanTaskSpec(key="work", role="writer"),),
    )

    with pytest.raises(ValueError, match="reserved"):
        state.session_metadata(plan, metadata={reserved_key: {"tampered": True}})


@pytest.mark.asyncio
async def test_goal_session_state_applies_delta_through_control_revision() -> None:
    service = goal_session_service()
    control = ControlPlane(service)
    state = GoalSessionState(control)
    base_plan = ExecutionPlan(
        name="goal-dynamic",
        goal=GoalSpec(objective="Research and write"),
        tasks=(
            PlanTaskSpec(
                key="research",
                role="researcher",
                contract=TaskContract(objective="Find facts."),
            ),
        ),
    )
    session = await state.create_session(
        base_plan,
        effective_execution_profile=goal_execution_profile(),
        orchestration=SessionOrchestration.AUTONOMOUS,
    )

    await service.mark_session_running(session.id)
    reserved = await control.reserve_decision_round(session.id)
    updated = (await state.plan_for_session(session.id)).apply_delta(
        PlanDelta(
            add_tasks=(
                PlanTaskSpec(
                    key="write",
                    role="writer",
                    requires=("research",),
                ),
            ),
            update_tasks=(
                PlanTaskSpec(
                    key="research",
                    role="researcher",
                    description="Find narrower facts.",
                ),
            ),
            rationale="add writer and revise research",
            feedback_refs=("gate://research/review",),
        ),
    )
    # A plan delta reaches Control only as an admitted orchestrator decision.
    await control.consume_orchestrator_decision(
        session.id,
        OrchestratorDecision(
            round=reserved.decision_rounds_used,
            trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
            expected_base_digest=reserved.workflow_digest,
            delta_digest="sha256:" + "d" * 64,
            revision=updated.to_goal_workflow_proposal(),
            reason="add writer and revise research",
            feedback_refs=("gate://research/review",),
        ),
    )
    stored = await service.get_session(session.id)

    assert [task.key for task in updated.tasks] == ["research", "write"]
    assert set(stored.nodes) == {"research", "write"}
    assert await state.plan_for_session(session.id) == updated
    assert stored.goal == base_plan.goal.model_dump(mode="json")
    assert "execution_plan" not in stored.metadata
    revision = stored.metadata["workflow_revisions"][-1]
    assert revision["reason"] == "add writer and revise research"
    assert revision["feedback_refs"] == ["gate://research/review"]
    assert revision["added_node_keys"] == ["write"]
    assert revision["changed_node_keys"] == ["research"]


@pytest.mark.asyncio
async def test_goal_session_state_rejects_corrupted_authoritative_digest() -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    control = ControlPlane(service)
    state = GoalSessionState(control)
    base_plan = ExecutionPlan(
        name="goal-authoritative",
        goal=GoalSpec(objective="Keep the authoritative graph"),
        tasks=(PlanTaskSpec(key="work", role="writer"),),
    )
    session = await state.create_session(
        base_plan,
        effective_execution_profile=goal_execution_profile(),
        orchestration=SessionOrchestration.AUTONOMOUS,
    )
    authoritative_blueprint = session.workflow_blueprint
    authoritative_digest = session.workflow_digest
    corrupted = await store.get(session.id)
    assert corrupted is not None
    corrupted.workflow_blueprint = corrupted.workflow_blueprint.model_copy(
        update={"name": "tampered-authoritative-blueprint"}
    )
    await store.put(corrupted)
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(RuntimeError, match="authoritative goal workflow"):
        await state.plan_for_session(session.id)
    with pytest.raises(RuntimeError, match="authoritative goal workflow"):
        state.plan_from_session(await service.get_session(session.id))

    stored = await service.get_session(session.id)
    assert stored.workflow_blueprint != authoritative_blueprint
    assert stored.workflow_digest == authoritative_digest
    assert "workflow_revisions" not in stored.metadata
    assert stored.model_dump(mode="json") == before


def test_session_service_has_no_add_workflow_nodes_shortcut() -> None:
    service = SessionService(InMemorySessionStore())

    assert not hasattr(service, "add_workflow_nodes")


@pytest.mark.asyncio
async def test_goal_session_direct_revision_rejects_projection_blueprint_mismatch() -> None:
    store = InMemorySessionStore()
    service = goal_session_service(store)
    state = GoalSessionState(ControlPlane(service))
    plan = ExecutionPlan(
        name="goal-authoritative",
        goal=GoalSpec(objective="Keep plan and graph atomic"),
        tasks=(PlanTaskSpec(key="work", role="writer"),),
    )
    session = await state.create_session(
        plan,
        effective_execution_profile=goal_execution_profile(),
        orchestration=SessionOrchestration.AUTONOMOUS,
    )
    revised_blueprint = plan.to_blueprint().model_copy(
        update={
            "nodes": (
                *plan.to_blueprint().nodes,
                WorkflowNodeSpec(
                    key="review",
                    role="reviewer",
                    requires=("work",),
                ),
            )
        }
    )
    before = (await service.get_session(session.id)).model_dump(mode="json")

    with pytest.raises(ValueError, match="only through an orchestrator decision"):
        await service.apply_workflow_revision(
            session.id,
            WorkflowRevision(
                expected_base_digest=session.workflow_digest,
                revised_blueprint=revised_blueprint,
                reason="submit mismatched plan projection",
            ),
        )

    after = (await service.get_session(session.id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
async def test_goal_session_restart_recovers_plan_losslessly() -> None:
    store = InMemorySessionStore()
    first_state = GoalSessionState(ControlPlane(goal_session_service(store)))
    quality = GoalArtifactQualityContract(semantic_rubric=SemanticRubric(
        checks=(SemanticRubricCheck(name="clarity", description="Clear report"),),
    ))
    goal = GoalSpec(
        objective="Publish a verified report",
        expected_artifacts=("report.md",),
        quality_contract=quality,
    )
    plan = ExecutionPlan(
        name="restartable-goal",
        goal=goal,
        tasks=(
            PlanTaskSpec(
                key="publish",
                role="writer",
                goal_quality_target=True,
                contract=TaskContract(
                    expected_artifacts=("report.md",),
                    quality_contract=quality,
                ),
                config={"temperature": 0.2},
            ),
        ),
        rationale="single authoritative projection",
        metadata={"planner_diagnostics": {"attempt": 1}},
    )
    session = await first_state.create_session(
        plan,
        effective_execution_profile=goal_execution_profile(),
        orchestration=SessionOrchestration.AUTONOMOUS,
    )

    restarted_service = goal_session_service(store)
    restarted_state = GoalSessionState(ControlPlane(restarted_service))
    recovered = await restarted_state.plan_for_session(session.id)

    assert recovered == plan
    assert recovered.tasks[0].goal_quality_target is True
    stored = await restarted_service.get_session(session.id)
    assert "execution_plan" not in stored.metadata
