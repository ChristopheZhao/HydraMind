"""PLAN-002 cumulative repair and typed retry production boundaries."""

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
    planning_diagnostics,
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


async def invoke(planner: ModelGoalPlanner, operation: str) -> Any:
    if operation == "initial":
        return await planner.initial_plan(GOAL)
    return await planner.revise_plan(GOAL, CURRENT, ("revise explicitly",))


@pytest.fixture
def diagnostics_records(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    original = planning_diagnostics.planner_diagnostics

    def record(**kwargs: Any) -> dict[str, Any]:
        diagnostics = original(**kwargs)
        records.append(diagnostics)
        return diagnostics

    monkeypatch.setattr(planning_diagnostics, "planner_diagnostics", record)
    return records


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("cap", [0, 1, 2, 5])
async def test_syntax_and_semantic_repairs_share_one_operation_cap(
    operation: str, cap: int, diagnostics_records: list[dict[str, Any]]
) -> None:
    invalid = '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'
    valid = VALID_PLAN if operation == "initial" else VALID_DELTA
    provider = MockProvider(
        scripted=[ScriptedTurn(content=s) for s in ("not JSON", invalid, valid)]
    )
    error = None
    result = None
    try:
        result = await invoke(
            ModelGoalPlanner(provider, max_json_repairs=cap, max_invoke_retries=0), operation
        )
    except PlannerOutputError as exc:
        error = exc
    calls = len(provider.invocations)
    diagnostics = diagnostics_records[0]
    facts = {
        "operation": operation,
        "cap": cap,
        "calls": calls,
        "diagnostics": diagnostics,
    }
    assert calls <= 1 + cap, facts
    assert diagnostics["invoke_attempts"] == calls, facts
    assert diagnostics["repair_count"] == min(cap, 2), facts
    assert diagnostics["retry_count"] == 0, facts
    if cap < 2:
        assert error is not None and result is None, facts
        assert calls == 1 + cap, facts
        assert diagnostics["status"] == "failed", facts
    else:
        assert error is None and result is not None, facts
        assert result.metadata["planner_diagnostics"]["repair_count"] == 2, facts
        assert result.metadata["planner_diagnostics"]["invoke_attempts"] == 3, facts


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
async def test_new_operation_receives_its_own_budget(operation: str) -> None:
    valid = VALID_PLAN if operation == "initial" else VALID_DELTA
    provider = MockProvider(
        scripted=[ScriptedTurn(content=s) for s in ("not JSON", valid, "not JSON", valid)]
    )
    planner = ModelGoalPlanner(provider, max_json_repairs=1, max_invoke_retries=0)
    for _ in range(2):
        result = await invoke(planner, operation)
        diagnostics = result.metadata["planner_diagnostics"]
        assert diagnostics["repair_count"] == 1
        assert diagnostics["invoke_attempts"] == 2
    assert len(provider.invocations) == 4


class FailureProvider(MockProvider):
    def __init__(self, error: BaseException, valid: str, failures: int = 1) -> None:
        super().__init__(scripted=[ScriptedTurn(content=valid)])
        self.error = error
        self.failures = failures
        self.calls = 0

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return await super().complete(*args, **kwargs)


def failure(kind: str) -> BaseException:
    if kind == "unknown":
        return RuntimeError("unknown programming failure")
    if kind == "cancel":
        return asyncio.CancelledError("cancelled")
    if kind == "timeout":
        return TimeoutError("unclassified timeout")
    if kind == "default":
        return ProviderInvocationError(
            ProviderFailure(
                provider="synthetic",
                kind=ProviderFailureKind.RESPONSE,
                safe_message="retryability not declared",
            )
        )
    return ProviderInvocationError(
        ProviderFailure(
            provider="synthetic",
            kind=ProviderFailureKind.TRANSPORT,
            safe_message="synthetic transport",
            retryable=kind == "true",
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize(
    "kind", ["false", "unknown", "timeout", "default", "cancel", "true"]
)
async def test_only_explicit_retryable_provider_failure_is_retried(
    operation: str, kind: str, diagnostics_records: list[dict[str, Any]]
) -> None:
    error = failure(kind)
    provider = FailureProvider(error, VALID_PLAN if operation == "initial" else VALID_DELTA)
    caught = None
    result = None
    try:
        result = await invoke(ModelGoalPlanner(provider, max_invoke_retries=2), operation)
    except (RuntimeError, TimeoutError, asyncio.CancelledError) as exc:
        caught = exc
    facts = {
        "kind": kind,
        "calls": provider.calls,
        "result": result is not None,
        "caught": type(caught).__name__,
    }
    assert provider.calls == (2 if kind == "true" else 1), facts
    diagnostics = diagnostics_records[0]
    assert diagnostics["invoke_attempts"] == provider.calls, facts
    assert diagnostics["retry_count"] == (1 if kind == "true" else 0), facts
    assert diagnostics["repair_count"] == 0, facts
    if kind == "true":
        assert result.metadata["planner_diagnostics"]["retry_count"] == 1, facts
    else:
        assert caught is error and result is None, facts
        if kind != "cancel":
            assert diagnostics["status"] == "failed", facts


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("retry_cap", [0, 1, 2])
async def test_retryable_failure_stops_at_declared_limit(
    operation: str, retry_cap: int, diagnostics_records: list[dict[str, Any]]
) -> None:
    error = failure("true")
    provider = FailureProvider(error, VALID_PLAN, failures=99)
    with pytest.raises(ProviderInvocationError) as caught:
        await invoke(
            ModelGoalPlanner(provider, max_json_repairs=2, max_invoke_retries=retry_cap),
            operation,
        )
    assert caught.value is error
    assert provider.calls == 1 + retry_cap
    diagnostics = diagnostics_records[0]
    assert diagnostics["invoke_attempts"] == 1 + retry_cap
    assert diagnostics["retry_count"] == retry_cap
    assert diagnostics["repair_count"] == 0
    assert diagnostics["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("cap", [1, 2])
async def test_transport_retry_does_not_regrant_logical_repair_budget(
    operation: str, cap: int, diagnostics_records: list[dict[str, Any]]
) -> None:
    invalid = '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'
    valid = VALID_PLAN if operation == "initial" else VALID_DELTA

    class InterleavedProvider(MockProvider):
        def __init__(self) -> None:
            super().__init__(
                scripted=[ScriptedTurn(content=s) for s in ("not JSON", invalid, valid)]
            )
            self.calls = 0

        async def complete(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls in (1, 3):
                raise failure("true")
            return await super().complete(*args, **kwargs)

    provider = InterleavedProvider()
    result = None
    caught = None
    try:
        result = await invoke(
            ModelGoalPlanner(provider, max_json_repairs=cap, max_invoke_retries=1), operation
        )
    except PlannerOutputError as exc:
        caught = exc
    diagnostics = diagnostics_records[0]
    facts = {
        "cap": cap,
        "calls": provider.calls,
        "diagnostics": diagnostics,
    }
    assert provider.calls <= (1 + cap) * 2, facts
    assert diagnostics["invoke_attempts"] == provider.calls, facts
    assert diagnostics["retry_count"] == 2, facts
    assert diagnostics["repair_count"] == cap, facts
    if cap == 1:
        assert caught is not None and result is None, facts
        assert provider.calls == 4, facts
        assert diagnostics["status"] == "failed", facts
    else:
        assert result.metadata["planner_diagnostics"]["repair_count"] == 2, facts
        assert result.metadata["planner_diagnostics"]["retry_count"] == 2, facts
        assert provider.calls == 5, facts


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("repair_phase", ["json_repair", "semantic_repair"])
@pytest.mark.parametrize("kind", ["false", "unknown", "timeout", "default", "cancel", "true"])
async def test_repair_requests_preserve_failure_retryability(
    operation: str,
    repair_phase: str,
    kind: str,
    diagnostics_records: list[dict[str, Any]],
) -> None:
    error = failure(kind)
    invalid = '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'
    valid = VALID_PLAN if operation == "initial" else VALID_DELTA

    class RepairFailureProvider(MockProvider):
        def __init__(self) -> None:
            first = "not JSON" if repair_phase == "json_repair" else invalid
            super().__init__(scripted=[ScriptedTurn(content=s) for s in (first, valid)])
            self.calls = 0

        async def complete(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls == 2:
                raise error
            return await super().complete(*args, **kwargs)

    provider = RepairFailureProvider()
    result = None
    caught = None
    try:
        result = await invoke(
            ModelGoalPlanner(provider, max_json_repairs=1, max_invoke_retries=2), operation
        )
    except (RuntimeError, TimeoutError, asyncio.CancelledError) as exc:
        caught = exc
    diagnostics = diagnostics_records[0]
    assert provider.calls == (3 if kind == "true" else 2)
    assert diagnostics["invoke_attempts"] == provider.calls
    assert diagnostics["repair_count"] == 1
    assert diagnostics["retry_count"] == (1 if kind == "true" else 0)
    assert diagnostics["phases"] == [operation, repair_phase]
    if kind == "true":
        assert caught is None and result is not None
        assert result.metadata["planner_diagnostics"] == diagnostics
        assert diagnostics["status"] == "succeeded"
    else:
        assert caught is error and result is None
        if kind != "cancel":
            assert diagnostics["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
@pytest.mark.parametrize("repair_phase", ["json_repair", "semantic_repair"])
async def test_retryable_repair_failure_stops_at_its_request_limit(
    operation: str, repair_phase: str, diagnostics_records: list[dict[str, Any]]
) -> None:
    error = failure("true")
    invalid = '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'

    class RepairExhaustionProvider(MockProvider):
        def __init__(self) -> None:
            first = "not JSON" if repair_phase == "json_repair" else invalid
            super().__init__(scripted=[ScriptedTurn(content=first)])
            self.calls = 0

        async def complete(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls > 1:
                raise error
            return await super().complete(*args, **kwargs)

    provider = RepairExhaustionProvider()
    with pytest.raises(ProviderInvocationError) as caught:
        await invoke(
            ModelGoalPlanner(provider, max_json_repairs=5, max_invoke_retries=2), operation
        )
    diagnostics = diagnostics_records[0]
    assert caught.value is error
    assert provider.calls == diagnostics["invoke_attempts"] == 4
    assert diagnostics["repair_count"] == 1
    assert diagnostics["retry_count"] == 2
    assert diagnostics["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
async def test_each_logical_request_can_consume_its_retry_budget(
    operation: str, diagnostics_records: list[dict[str, Any]]
) -> None:
    invalid = '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'
    valid = VALID_PLAN if operation == "initial" else VALID_DELTA

    class RetryEachRequestProvider(MockProvider):
        def __init__(self) -> None:
            super().__init__(
                scripted=[ScriptedTurn(content=s) for s in ("not JSON", invalid, valid)]
            )
            self.prompts: list[str] = []

        async def complete(self, *args: Any, **kwargs: Any) -> Any:
            self.prompts.append(args[0][0].content)
            if len(self.prompts) % 3:
                raise failure("true")
            return await super().complete(*args, **kwargs)

    provider = RetryEachRequestProvider()
    result = await invoke(
        ModelGoalPlanner(provider, max_json_repairs=2, max_invoke_retries=2), operation
    )
    diagnostics = diagnostics_records[0]
    assert diagnostics == result.metadata["planner_diagnostics"]
    assert diagnostics["invoke_attempts"] == len(provider.prompts) == (1 + 2) * (1 + 2)
    assert diagnostics["repair_count"] == 2
    assert diagnostics["retry_count"] == 6
    for offset in (0, 3, 6):
        assert len(set(provider.prompts[offset : offset + 3])) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first_operation", ["initial", "revise"])
async def test_failed_operation_does_not_consume_the_next_operations_budget(
    first_operation: str, diagnostics_records: list[dict[str, Any]]
) -> None:
    next_operation = "revise" if first_operation == "initial" else "initial"
    valid = VALID_PLAN if next_operation == "initial" else VALID_DELTA
    provider = MockProvider(
        scripted=[
            ScriptedTurn(content=s)
            for s in ("not JSON", "still not JSON", "not JSON", valid)
        ]
    )
    planner = ModelGoalPlanner(provider, max_json_repairs=1, max_invoke_retries=0)
    with pytest.raises(PlannerOutputError, match="planner JSON repair failed"):
        await invoke(planner, first_operation)
    result = await invoke(planner, next_operation)
    first, following = diagnostics_records
    assert first is not following
    assert first["status"] == "failed"
    assert following["status"] == "succeeded"
    for diagnostics in diagnostics_records:
        assert diagnostics["invoke_attempts"] == 2
        assert diagnostics["repair_count"] == 1
        assert diagnostics["retry_count"] == 0
    assert result.metadata["planner_diagnostics"] == following
    assert len(provider.invocations) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initial", "revise"])
async def test_semantic_repair_failure_has_truthful_diagnostics(
    operation: str, diagnostics_records: list[dict[str, Any]]
) -> None:
    invalid = '{"tasks":[]}' if operation == "initial" else '{"remove_task_keys":["missing"]}'
    provider = MockProvider(scripted=[ScriptedTurn(content=invalid)] * 2)
    with pytest.raises(PlannerOutputError, match=r"planner (plan|delta) repair failed"):
        await invoke(
            ModelGoalPlanner(provider, max_json_repairs=5, max_invoke_retries=2), operation
        )
    diagnostics = diagnostics_records[0]
    assert diagnostics["status"] == "failed"
    assert diagnostics["invoke_attempts"] == len(provider.invocations) == 2
    assert diagnostics["repair_count"] == 1
    assert diagnostics["retry_count"] == 0
