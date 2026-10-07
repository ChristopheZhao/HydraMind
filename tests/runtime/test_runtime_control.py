"""Runtime control-plane assembly tests for persisted gate profiles."""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    InMemorySessionStore,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_contracts import (
    EXECUTION_INTEGRITY_CONTRACT,
    gate_profile_digest,
)
from hydramind.control.states import SessionOrchestration
from hydramind.runtime import load_workflow_blueprint
from hydramind.runtime_control import (
    build_goal_control_runtime,
    build_workflow_control_runtime,
)


async def _consume(runtime, session_id: str, *, output: dict):
    execution = await runtime.control.open_node_execution(
        session_id,
        "write",
        harness_id="runtime-control-test",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-runtime-control",
    )
    report = AgentReport(
        node_key="write",
        agent_id="writer",
        harness_id="runtime-control-test",
        execution_id=execution.id,
        trace_id="trace-runtime-control",
        output=output,
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key="write",
        execution_id=execution.id,
        trace_id="trace-runtime-control",
        harness_id="runtime-control-test",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="write",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    return await runtime.control.consume_execution_outcome(session_id, outcome)


@pytest.mark.asyncio
async def test_goal_control_runtime_uses_injected_store_and_fails_closed() -> None:
    store = InMemorySessionStore()
    runtime = build_goal_control_runtime(
        session_store=store,
        session_store_kind="memory",
        store_path=None,
        emitter=None,
    )
    blueprint = WorkflowBlueprint(
        name="control",
        nodes=(
            WorkflowNodeSpec(
                key="write",
                role="writer",
                gate_policy=BUILTIN_REQUIRED_GATE_POLICY,
                config={
                    "task_contract": {
                        "expected_artifacts": ["report.md"],
                    }
                },
            ),
        ),
    )
    session = await runtime.service.create_session(blueprint, orchestration=SessionOrchestration.DECLARED)

    decision = await _consume(runtime, session.id, output={"draft": "v1"})
    stored = await runtime.service.get_session(session.id)

    assert runtime.store is store
    assert runtime.control.service is runtime.service
    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert stored.status is SessionStatus.WAITING_GATE
    halting = stored.nodes["write"].latest_gate().halting_fact
    assert (halting.status.value, halting.reason_code) == (
        "unverifiable",
        "evaluator_returned_no_result",
    )


@pytest.mark.asyncio
async def test_workflow_control_runtime_loads_profile_bound_gates_py(tmp_path) -> None:
    profile_ref = "test.workflow-profile"
    contract_ref = "test.workflow-review"
    digest = gate_profile_digest(
        profile_ref=profile_ref,
        profile_version="1",
        contract_refs=(EXECUTION_INTEGRITY_CONTRACT, (contract_ref, "1")),
    )
    workflow = tmp_path / "workflow.yaml"
    workflow.write_text(
        f"""
name: control
nodes:
  - key: write
    role: writer
    gate_policy:
      mode: required
      profile_ref: {profile_ref}
      profile_version: "1"
      profile_digest: {digest}
""",
        encoding="utf-8",
    )
    (tmp_path / "gates.py").write_text(
        f"""
from hydramind.gating import GateContract, GateRegistry
from tests.gate_facts import FixedFactEvaluator


def build_gate_registry():
    return GateRegistry(
        [FixedFactEvaluator(
            GateContract(
                ref="{contract_ref}",
                description="workflow review required",
                applies_to_nodes=("write",),
            )
        )],
        profile_ref="{profile_ref}",
        profile_version="1",
    )
""",
        encoding="utf-8",
    )
    runtime = build_workflow_control_runtime(
        workflow_path=workflow,
        session_store=None,
        session_store_kind="memory",
        store_path=None,
        emitter=None,
    )
    session = await runtime.service.create_session(load_workflow_blueprint(workflow), orchestration=SessionOrchestration.DECLARED)

    decision = await _consume(runtime, session.id, output={"draft": "v1"})

    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate is not None
    assert decision.gate.name == f"review_check:{contract_ref}"
    feedback = decision.gate.result.evaluator_results[-1].feedback
    assert feedback[0].message == "workflow review required"


@pytest.mark.asyncio
async def test_workflow_without_custom_gates_requires_explicit_no_gate_policy(
    tmp_path,
) -> None:
    workflow = tmp_path / "workflow.yaml"
    policy = BUILTIN_NO_GATE_POLICY
    workflow.write_text(
        f"""
name: control
nodes:
  - key: write
    role: writer
    gate_policy:
      mode: {policy.mode.value}
      profile_ref: {policy.profile_ref}
      profile_version: "{policy.profile_version}"
      profile_digest: {policy.profile_digest}
""",
        encoding="utf-8",
    )
    runtime = build_workflow_control_runtime(
        workflow_path=workflow,
        session_store=InMemorySessionStore(),
        session_store_kind="memory",
        store_path=None,
        emitter=None,
    )
    session = await runtime.service.create_session(load_workflow_blueprint(workflow), orchestration=SessionOrchestration.DECLARED)

    decision = await _consume(runtime, session.id, output={"draft": "v1"})

    assert decision.kind is RuntimeDecisionKind.CONTINUE
    assert runtime.control.service is runtime.service
