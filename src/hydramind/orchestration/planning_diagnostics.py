"""Internal diagnostic helpers for model-backed planning."""

from __future__ import annotations

from typing import Any

from hydramind.orchestration.planning_contracts import ExecutionPlan, PlanDelta


def planner_diagnostics(*, operation: str, phase: str) -> dict[str, Any]:
    return {"operation": operation, "phase": phase, "status": "succeeded"}


def with_planner_diagnostics(
    plan: ExecutionPlan,
    diagnostics: dict[str, Any],
) -> ExecutionPlan:
    metadata = {**plan.metadata, "planner_diagnostics": dict(diagnostics)}
    return plan.model_copy(update={"metadata": metadata})


def with_delta_diagnostics(
    delta: PlanDelta,
    diagnostics: dict[str, Any],
) -> PlanDelta:
    metadata = {**delta.metadata, "planner_diagnostics": dict(diagnostics)}
    return delta.model_copy(update={"metadata": metadata})


__all__ = [
    "planner_diagnostics",
    "with_delta_diagnostics",
    "with_planner_diagnostics",
]
