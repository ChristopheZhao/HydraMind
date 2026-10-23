"""Strict workflow-YAML gate-policy loading tests."""

from __future__ import annotations

import pytest

from hydramind.control import BUILTIN_NO_GATE_POLICY, BUILTIN_REQUIRED_GATE_POLICY
from hydramind.control.workflow_contract import WorkflowAdmissionError, validate_workflow_blueprint
from hydramind.runtime import load_workflow_blueprint


def test_loader_persists_explicit_canonical_no_gate_policy(tmp_path) -> None:
    policy = BUILTIN_NO_GATE_POLICY
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: explicit-policy
nodes:
  - key: work
    role: writer
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )

    blueprint = load_workflow_blueprint(workflow)

    assert blueprint.nodes[0].gate_policy == policy


@pytest.mark.parametrize(
    ("gate_policy_yaml", "message"),
    [
        (
            """
      mode: required
      profile_ref: profile
      profile_version: "1"
""",
            "fields invalid",
        ),
        (
            """
      mode: inferred
      profile_ref: profile
      profile_version: "1"
      profile_digest: sha256:0000000000000000000000000000000000000000000000000000000000000000
""",
            "required|no_gate_required",
        ),
    ],
)
def test_loader_rejects_incomplete_or_inferred_policy(
    tmp_path,
    gate_policy_yaml: str,
    message: str,
) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: invalid-policy
nodes:
  - key: work
    role: writer
    gate_policy:
{gate_policy_yaml}
""",
        encoding="utf-8",
    )

    with pytest.raises((TypeError, ValueError), match=message):
        load_workflow_blueprint(workflow)


def test_loader_rejects_gate_policy_hidden_in_config(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: hidden-policy
nodes:
  - key: work
    role: writer
    config:
      gate_policy:
        mode: no_gate_required
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="top-level typed field"):
        load_workflow_blueprint(workflow)


def test_static_workflow_rejects_no_gate_with_verification_obligations(
    tmp_path,
) -> None:
    policy = BUILTIN_NO_GATE_POLICY
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: invalid-no-gate
nodes:
  - key: work
    role: writer
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
    config:
      task_contract:
        expected_artifacts: [report.md]
""",
        encoding="utf-8",
    )

    blueprint = load_workflow_blueprint(workflow)
    with pytest.raises(WorkflowAdmissionError, match="verification obligations"):
        validate_workflow_blueprint(blueprint)


def test_loader_derives_omitted_policy_from_task_contract_like_goal_nodes(
    tmp_path,
) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: derived-policy
nodes:
  - key: plain
    role: writer
  - key: delivers
    role: writer
    config:
      task_contract:
        expected_artifacts: [report.md]
""",
        encoding="utf-8",
    )

    blueprint = load_workflow_blueprint(workflow)

    policies = {node.key: node.gate_policy for node in blueprint.nodes}
    assert policies == {
        "plain": BUILTIN_NO_GATE_POLICY,
        "delivers": BUILTIN_REQUIRED_GATE_POLICY,
    }
    validate_workflow_blueprint(blueprint)


def test_loader_rejects_malformed_task_contract_when_deriving_policy(tmp_path) -> None:
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        """
name: bad-contract
nodes:
  - key: work
    role: writer
    config:
      task_contract: [report.md]
""",
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="task_contract must be a mapping"):
        load_workflow_blueprint(workflow)
