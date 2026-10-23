"""Model-backed goal planner."""

from __future__ import annotations

import json

import pytest

import hydramind.orchestration as orchestration_api
import hydramind.orchestration.builtin_prompts.planner as planner_prompts
import hydramind.orchestration.planning as planning_module
import hydramind.orchestration.planning_diagnostics as planning_diagnostics
import hydramind.orchestration.planning_invocation as planning_invocation
from hydramind.control import ControlPlane
from hydramind.harness import (
    ModelRouter,
    ProviderFailure,
    ProviderFailureKind,
    ProviderInvocationError,
    RouteRole,
    Usage,
)
from hydramind.memory import InMemoryMemoryStore, MemoryScope
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    MemoryContextPolicy,
    MemoryContextQuery,
    ModelGoalPlanner,
    PlanDelta,
    StoreMemoryContextRetriever,
)
from hydramind.orchestration.planning import ORCHESTRATOR_INVOCATION_KEY
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import goal_session_service, verifier_gate_fn


def test_model_goal_planner_helpers_stay_on_internal_boundaries() -> None:
    assert callable(planner_prompts.render_initial_plan_prompt)
    assert callable(planner_prompts.render_revise_plan_prompt)
    assert callable(planning_diagnostics.planner_diagnostics)
    assert callable(planning_diagnostics.with_planner_diagnostics)
    assert callable(planning_diagnostics.with_delta_diagnostics)
    assert callable(planning_invocation.PlannerJsonInvoker)
    assert not hasattr(planning_module, "StaticGoalPlanner")
    assert not hasattr(planning_module, "FallbackGoalPlanner")
    assert "_initial_plan_prompt" not in planning_module.__dict__
    assert "_revise_plan_prompt" not in planning_module.__dict__
    assert "_planner_json_repair_prompt" not in planning_module.__dict__
    assert "_planner_diagnostics" not in planning_module.__dict__
    assert "_with_planner_diagnostics" not in planning_module.__dict__
    assert not hasattr(ModelGoalPlanner, "_invoke_planner_json")
    assert not hasattr(ModelGoalPlanner, "_repair_planner_json")
    assert not hasattr(ModelGoalPlanner, "_invoke_harness")
    assert "builtin_prompts" not in orchestration_api.__all__
    assert "planning_diagnostics" not in orchestration_api.__all__
    assert "planning_invocation" not in orchestration_api.__all__
    assert "planning_static" not in orchestration_api.__all__


@pytest.mark.asyncio
async def test_model_goal_planner_builds_execution_plan_from_json() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="""
                {
                  "name": "goal-research-report",
                  "rationale": "split research and writing",
                  "tasks": [
                    {
                      "key": "research",
                      "role": "researcher",
                      "execution_mode": "direct",
                      "description": "collect facts",
                      "tools": ["search.web"],
                      "expected_artifacts": ["research.txt"]
                    },
                    {
                      "key": "write",
                      "role": "writer",
                      "description": "write report",
                      "requires": ["research"],
                      "tools": ["artifact.write_text"],
                      "execution_mode": "subagent",
                      "expected_artifacts": ["report.md"]
                    }
                  ]
                }
                """
            )
        ]
    )
    goal = GoalSpec(
        objective="Research HydraMind and write report",
        available_tools=("search.web", "artifact.write_text"),
    )

    plan = await ModelGoalPlanner(backend).initial_plan(goal)

    assert plan.name == "goal-research-report"
    assert [task.key for task in plan.tasks] == ["research", "write"]
    assert plan.tasks[1].requires == ("research",)
    assert plan.tasks[1].execution_mode == "subagent"
    assert plan.tasks[1].contract.expected_artifacts == ("report.md",)
    assert plan.metadata["planner_diagnostics"] == {
        "operation": "initial_plan",
        "phase": "initial",
        "status": "succeeded",
    }
    assert len(backend.invocations) == 1
    assert backend.invocations[0]["role"] == "planner"
    assert backend.invocations[0]["system"] == planner_prompts.PLANNER_SYSTEM


@pytest.mark.asyncio
async def test_model_goal_planner_sets_no_output_cap_of_its_own() -> None:
    """The output cap comes from the route config, never from a planner default."""

    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content='{"name": "p", "tasks": [{"key": "t", "role": "r", '
                '"execution_mode": "direct", "description": "d"}]}'
            )
        ]
    )

    await ModelGoalPlanner(backend).initial_plan(GoalSpec(objective="write"))

    assert backend.invocations[0]["max_tokens"] is None


@pytest.mark.asyncio
async def test_model_goal_planner_injects_opted_in_memory_context() -> None:
    store = InMemoryMemoryStore()
    await store.append(
        MemoryScope.WORKFLOW,
        "goal-research-report",
        "episode.previous",
        {"finding": "prefer concise reports"},
    )
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="""
                {
                  "name": "goal-with-memory",
                  "tasks": [
                    {"key": "write", "role": "writer", "execution_mode": "direct"}
                  ]
                }
                """
            )
        ]
    )
    goal = GoalSpec(
        objective="Write a report using prior lessons",
        memory_context=MemoryContextPolicy(
            enabled=True,
            queries=(
                MemoryContextQuery(
                    scope=MemoryScope.WORKFLOW,
                    scope_id="goal-research-report",
                    key_prefix="episode.",
                    limit=1,
                ),
            ),
        ),
    )

    plan = await ModelGoalPlanner(
        backend,
        memory_retriever=StoreMemoryContextRetriever(store),
    ).initial_plan(goal)

    prompt = json.loads(backend.invocations[0]["messages"][0].content)
    entries = prompt["memory_context"]["entries"]
    assert entries[0]["value"] == {"finding": "prefer concise reports"}
    assert entries[0]["evidence_ref"].startswith(
        "memory://workflow/goal-research-report/"
    )
    assert "memory_context" not in plan.metadata


@pytest.mark.asyncio
async def test_model_goal_planner_requires_policy_opt_in_for_memory_context() -> None:
    store = InMemoryMemoryStore()
    await store.append(MemoryScope.GLOBAL, "global", "episode.any", {"finding": "x"})
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content='{"name": "goal-no-memory", "tasks": [{"key": "work", "role": "executor", "execution_mode": "direct"}]}'
            )
        ]
    )

    await ModelGoalPlanner(
        backend,
        memory_retriever=StoreMemoryContextRetriever(store),
    ).initial_plan(GoalSpec(objective="do work"))

    prompt = json.loads(backend.invocations[0]["messages"][0].content)
    assert "memory_context" not in prompt


@pytest.mark.asyncio
async def test_model_goal_planner_preserves_goal_expected_artifacts() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="""
                {
                  "name": "goal-delivery-report",
                  "tasks": [
                    {
                      "key": "write",
                      "role": "writer",
                      "execution_mode": "direct",
                      "description": "write the report",
                      "expected_artifacts": ["reports/delivery.md"]
                    }
                  ]
                }
                """
            )
        ]
    )
    goal = GoalSpec(
        objective="Write the delivery report",
        expected_artifacts=("reports/delivery.md",),
    )

    plan = await ModelGoalPlanner(backend).initial_plan(goal)

    assert plan.tasks[0].contract.expected_artifacts == ("reports/delivery.md",)


@pytest.mark.asyncio
async def test_model_goal_planner_does_not_retry_a_retryable_invoke_failure() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content=json.dumps(
                    {"tasks": [{"key": "work", "role": "executor", "execution_mode": "direct"}]}
                )
            )
        ]
    )
    original_invoke = backend.complete
    calls = 0

    async def flaky_invoke(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ProviderInvocationError(
                ProviderFailure(
                    provider="mock",
                    kind=ProviderFailureKind.TIMEOUT,
                    safe_message="read operation timed out",
                    retryable=True,
                )
            )
        return await original_invoke(*args, **kwargs)

    backend.complete = flaky_invoke  # type: ignore[method-assign]

    # The queue owns redelivery; the planner makes one call and propagates.
    with pytest.raises(ProviderInvocationError, match="read operation timed out"):
        await ModelGoalPlanner(backend).initial_plan(GoalSpec(objective="do work"))
    assert calls == 1


@pytest.mark.asyncio
async def test_model_goal_planner_accepts_one_json_fenced_object() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="""
```json
{
  "name": "goal-fenced-json",
  "tasks": [{"key": "work", "role": "executor", "execution_mode": "direct"}]
}
```
"""
            )
        ]
    )

    plan = await ModelGoalPlanner(backend).initial_plan(GoalSpec(objective="do work"))

    assert plan.name == "goal-fenced-json"
    assert len(backend.invocations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("I would start by researching, then writing.", "non-JSON"),
        (
            'Here is the plan:\n```json\n{"name": "goal-embedded-json", "tasks": '
            '[{"key": "work", "role": "executor", "execution_mode": "direct"}]}\n```',
            "non-JSON",
        ),
        ('{"rationale": "too vague"}', "non-empty tasks list"),
    ],
    ids=["prose", "json-embedded-in-prose", "missing-tasks"],
)
async def test_model_goal_planner_refuses_output_without_a_repair_call(
    content: str, reason: str
) -> None:
    valid = json.dumps(
        {"tasks": [{"key": "work", "role": "executor", "execution_mode": "direct"}]}
    )
    backend = MockProvider(
        scripted=[ScriptedTurn(content=content), ScriptedTurn(content=valid)]
    )

    with pytest.raises(PlannerOutputError, match=reason):
        await ModelGoalPlanner(backend).initial_plan(GoalSpec(objective="do work"))

    assert len(backend.invocations) == 1


@pytest.mark.asyncio
async def test_model_goal_planner_rejects_undeclared_tools() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="""
                {
                  "tasks": [
                    {"key": "bad", "role": "executor", "execution_mode": "direct", "tools": ["shell.exec"]}
                  ]
                }
                """
            )
        ]
    )

    with pytest.raises(PlannerOutputError, match="undeclared tool"):
        await ModelGoalPlanner(backend).initial_plan(
            GoalSpec(objective="do work", available_tools=("search.web",))
        )


@pytest.mark.asyncio
async def test_model_goal_planner_builds_plan_delta_from_feedback() -> None:
    backend = MockProvider(
        scripted=[
            ScriptedTurn(
                content="""
                {
                  "tasks": [
                    {"key": "draft", "role": "writer", "execution_mode": "direct"}
                  ]
                }
                """
            ),
            ScriptedTurn(
                content="""
                {
                  "rationale": "add review after failed verifier",
                  "feedback_refs": ["quality failed"],
                  "add_tasks": [
                    {
                      "key": "review",
                      "role": "reviewer",
                      "execution_mode": "direct",
                      "requires": ["draft"]
                    }
                  ]
                }
                """
            ),
        ]
    )
    goal = GoalSpec(objective="draft and review")
    planner = ModelGoalPlanner(backend)
    plan = await planner.initial_plan(goal)

    delta = await planner.revise_plan(goal, plan, feedback=("quality failed",))
    updated = plan.apply_delta(delta)

    assert isinstance(delta, PlanDelta)
    assert delta.add_tasks[0].key == "review"
    assert delta.add_tasks[0].requires == ("draft",)
    assert delta.feedback_refs == ("quality failed",)
    assert delta.metadata["planner_diagnostics"]["operation"] == "revise_plan"
    assert updated.metadata["last_plan_delta_diagnostics"] == delta.metadata[
        "planner_diagnostics"
    ]


@pytest.mark.asyncio
async def test_orchestrator_plan_and_revise_each_emit_one_countable_event() -> None:
    backend = MockProvider(
        [
            ScriptedTurn(
                content=json.dumps(
                    {
                        "tasks": [
                            {"key": "draft", "role": "writer", "execution_mode": "direct"}
                        ]
                    }
                ),
                usage=Usage(input_tokens=11, output_tokens=7),
            ),
            ScriptedTurn(content='{"draft": "done"}'),
            ScriptedTurn(
                content=json.dumps(
                    {"rationale": "all done", "complete": True, "result_nodes": ["draft"]}
                ),
                usage=Usage(input_tokens=5, output_tokens=3),
            ),
        ]
    )
    observer = ListObserver()
    control = ControlPlane(goal_session_service(), gate_fn=verifier_gate_fn())
    agent = GoalDrivenOrchestratorAgent(
        provider=backend,
        control=control,
        emitter=Emitter([observer]),
        max_decision_rounds=3,
        decision_rounds_threshold=0,
    )

    session = await agent.run_goal(GoalSpec(objective="draft"))

    events = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED
    ]
    assert [event.detail["operation"] for event in events] == [
        "initial_plan",
        "revise_plan",
    ]
    assert [(event.detail["trigger"], event.detail["round"]) for event in events] == [
        ("initial", 1),
        ("ready_set_empty", 2),
    ]
    assert all(event.actor == "orchestrator" for event in events)
    assert all(event.session_id == session.id for event in events)
    assert [event.detail["usage"]["input_tokens"] for event in events] == [11, 5]
    assert [event.detail["usage"]["output_tokens"] for event in events] == [7, 3]
    assert all(event.detail["route_role"] == "planner" for event in events)
    assert "session orchestrator" in str(backend.invocations[0]["system"])
    stored = await control.service.get_session(session.id)
    assert ORCHESTRATOR_INVOCATION_KEY not in stored.goal_plan_annotations["metadata"]


@pytest.mark.asyncio
async def test_orchestrator_identity_keeps_the_planner_model_route() -> None:
    """Identity is orchestrator; routing unification is deferred to the owner."""

    backend = MockProvider(
        [
            ScriptedTurn(
                content=json.dumps(
                    {
                        "tasks": [
                            {"key": "draft", "role": "writer", "execution_mode": "direct"}
                        ]
                    }
                )
            )
        ]
    )
    plan = await ModelGoalPlanner(backend).initial_plan(GoalSpec(objective="draft"))

    route_role = backend.invocations[0]["role"]
    assert route_role == "planner"
    assert ModelRouter.from_env({}).resolve(route_role).role is RouteRole.PLANNER
    assert plan.metadata[ORCHESTRATOR_INVOCATION_KEY]["actor"] == "orchestrator"
