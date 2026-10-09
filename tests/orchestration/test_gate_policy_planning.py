"""Goal planning derives, persists, and reverse-validates node gate policy."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    TaskContract,
)
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.orchestration import PlanTaskSpec


def test_plan_task_injects_policy_from_verification_obligations() -> None:
    mechanism_only = PlanTaskSpec(key="plain", role="writer").to_workflow_node()
    verified = PlanTaskSpec(
        key="verified",
        role="writer",
        contract=TaskContract(expected_artifacts=("report.md",)),
    ).to_workflow_node()

    assert mechanism_only.gate_policy == BUILTIN_NO_GATE_POLICY
    assert verified.gate_policy == BUILTIN_REQUIRED_GATE_POLICY


def test_planner_config_cannot_override_framework_owned_policy() -> None:
    task = PlanTaskSpec(
        key="work",
        role="writer",
        config={"gate_policy": BUILTIN_NO_GATE_POLICY.model_dump(mode="json")},
    )

    with pytest.raises(WorkflowAdmissionError, match="shadows reserved typed field"):
        task.to_workflow_node()


def test_goal_recovery_rejects_gate_policy_drift() -> None:
    task = PlanTaskSpec(
        key="work",
        role="writer",
        contract=TaskContract(expected_artifacts=("report.md",)),
    )
    node = task.to_workflow_node().model_copy(
        update={"gate_policy": BUILTIN_NO_GATE_POLICY}
    )

    with pytest.raises(WorkflowAdmissionError, match="gate_policy does not match"):
        PlanTaskSpec.from_workflow_node(node)
