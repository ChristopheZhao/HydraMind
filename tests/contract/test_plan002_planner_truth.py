"""One orchestrator operation is one model call (PLAN-20261002-001 WP2b).

The planner neither repairs its output nor retries the provider inside a call:
malformed or inadmissible output is refused, and a provider error propagates.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from hydramind.harness import ProviderFailure, ProviderFailureKind, ProviderInvocationError
from hydramind.orchestration import (
    ExecutionPlan,
    GoalSpec,
    ModelGoalPlanner,
    PlanTaskSpec,
)
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.testing import MockProvider, ScriptedTurn

GOAL = GoalSpec(objective="test operation boundary")
CURRENT = ExecutionPlan(
    name="current",
    goal=GOAL,
    tasks=(PlanTaskSpec(key="work", role="executor", execution_mode="direct"),),
)
VALID_PLAN = json.dumps(
    {"tasks": [{"key": "work", "role": "executor", "execution_mode": "direct"}]}
)
VALID_DELTA = json.dumps(
    {"update_tasks": [{"key": "work", "role": "executor", "execution_mode": "direct"}]}
)


def valid(operation: str) -> str:
    return VALID_PLAN if operation == "initial" else VALID_DELTA


def inadmissible(operation: str) -> str:
    return '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'


async def invoke(planner: ModelGoalPlanner, operation: str) -> Any:
    if operation == "initial":
        return await planner.initial_plan(GOAL)
    return await planner.revise_plan(GOAL, CURRENT, ("revise explicitly",))


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("output", ["not JSON", "prose-wrapped", "inadmissible"])
async def test_refused_output_is_one_call_without_repair(
    operation: str, output: str
) -> None:
    first = {
        "not JSON": "not JSON",
        "prose-wrapped": f"I would start by...\n{valid(operation)}",
        "inadmissible": inadmissible(operation),
    }[output]
    provider = MockProvider(
        scripted=[ScriptedTurn(content=first), ScriptedTurn(content=valid(operation))]
    )

    with pytest.raises(PlannerOutputError):
        await invoke(ModelGoalPlanner(provider), operation)

    assert len(provider.invocations) == 1


class FailureProvider(MockProvider):
    def __init__(self, error: BaseException, valid: str) -> None:
        super().__init__(scripted=[ScriptedTurn(content=valid)])
        self.error = error
        self.calls = 0

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls == 1:
            raise self.error
        return await super().complete(*args, **kwargs)


def failure(kind: str) -> BaseException:
    if kind == "unknown":
        return RuntimeError("unknown programming failure")
    if kind == "cancel":
        return asyncio.CancelledError("cancelled")
    if kind == "timeout":
        return TimeoutError("unclassified timeout")
    return ProviderInvocationError(
        ProviderFailure(
            provider="synthetic",
            kind=ProviderFailureKind.TRANSPORT,
            safe_message="synthetic transport",
            retryable=kind == "retryable",
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("kind", ["retryable", "non-retryable", "unknown", "timeout", "cancel"])
async def test_provider_failure_propagates_without_in_call_retry(
    operation: str, kind: str
) -> None:
    error = failure(kind)
    provider = FailureProvider(error, valid(operation))

    with pytest.raises(type(error)) as caught:
        await invoke(ModelGoalPlanner(provider), operation)

    assert caught.value is error
    assert provider.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
async def test_accepted_output_reports_operation_phase_and_status_only(
    operation: str,
) -> None:
    provider = MockProvider(scripted=[ScriptedTurn(content=valid(operation))])

    result = await invoke(ModelGoalPlanner(provider), operation)

    assert result.metadata["planner_diagnostics"] == {
        "operation": f"{operation}_plan" if operation == "initial" else "revise_plan",
        "phase": operation,
        "status": "succeeded",
    }
    assert len(provider.invocations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first_operation", ["initial", "revise"])
async def test_refused_operation_does_not_touch_the_next_operation(
    first_operation: str,
) -> None:
    next_operation = "revise" if first_operation == "initial" else "initial"
    provider = MockProvider(
        scripted=[ScriptedTurn(content="not JSON"), ScriptedTurn(content=valid(next_operation))]
    )
    planner = ModelGoalPlanner(provider)

    with pytest.raises(PlannerOutputError, match="non-JSON"):
        await invoke(planner, first_operation)
    result = await invoke(planner, next_operation)

    assert result.metadata["planner_diagnostics"]["status"] == "succeeded"
    assert len(provider.invocations) == 2
