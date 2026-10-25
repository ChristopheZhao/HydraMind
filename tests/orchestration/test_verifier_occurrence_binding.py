"""Real verifier occurrence admission and main recovery from durable check facts."""
from __future__ import annotations

import json

import pytest

from hydramind.control import (
    BUILTIN_REQUIRED_GATE_POLICY,
    ControlPlane,
    DecisionActorKind,
    ExecutionLeaseMode,
    GateRoute,
    InMemorySessionStore,
    NodeResolution,
    RuntimeDecisionKind,
    SessionService,
    SessionStatus,
    TaskContract,
    VerifierProofStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator
from hydramind.harness import StopReason, ToolCall
from hydramind.orchestration import GoalSpec, OrchestratorAgent, TaskContractVerifierRunner
from hydramind.orchestration.goal_repair import returned_node_facts
from hydramind.runtime import build_goal_runtime_bundle
from hydramind.testing import MockProvider, ScriptedTurn


@pytest.mark.asyncio
@pytest.mark.parametrize("target_scope", ["next-attempt", "other-session"])
async def test_old_real_proof_cannot_authorize_new_attempt_after_artifact_disappears(tmp_path, target_scope):
    artifact = tmp_path / "report.md"
    artifact.write_text("original evidence", encoding="utf-8")
    config = {"task_contract": TaskContract(expected_artifacts=("report.md",)).model_dump(mode="json")}
    service = SessionService(InMemorySessionStore())
    gate = GateRegistry(
        (VerifierFeedbackEvaluator(),),
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()
    control = ControlPlane(service, gate_fn=gate)
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content="done"), ScriptedTurn(content="done")]),
        control=control,
        workflow=WorkflowBlueprint(name="proof-occurrence", nodes=(
            WorkflowNodeSpec(
                key="write", role="writer", config=config,
                gate_policy=BUILTIN_REQUIRED_GATE_POLICY,
            ),
        )),
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    async def execute(trace):
        attempt = await control.open_node_execution(
            session.id, "write", harness_id=agent._execution_harness.name,
            lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id=trace,
        )
        return await agent._invoke_for_node(
            session=await service.get_session(session.id), node_key="write", agent_role="writer",
            node_config=config, execution_id=attempt.id, trace_id=trace,
        )

    original = await execute("first-trace")
    assert original.verifier_evidence[0].proof_status is VerifierProofStatus.PROVEN
    await control.abort_node_execution(
        session.id, original.execution_id, lease_token=None, reason="worker stopped before submission",
    )
    if target_scope == "other-session":
        session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
        assert session.id != original.session_id
    artifact.unlink()
    current = await execute("second-trace")
    assert current.execution_id != original.execution_id
    assert current.verifier_evidence[0].proof_status is VerifierProofStatus.FAILED
    snapshot = await service.get_session(session.id)
    fresh_gate = await gate(snapshot, snapshot.nodes["write"], current)
    assert fresh_gate.disposition.value == "safety_halt"
    assert fresh_gate.evaluator_results[-1].status.value == "failed"

    stale = current.model_copy(update={
        "report": current.report.model_copy(update={"verifier_results": original.verifier_evidence}),
        "verifier_evidence": original.verifier_evidence,
    })
    decision = await control.consume_execution_outcome(session.id, stale)
    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate_route is GateRoute.UNVERIFIABLE
    stored = await service.get_session(session.id)
    attempt = stored.nodes["write"].latest_attempt()
    assert attempt.committed_gate_result.evaluator_results[-1].reason_code == "verifier_occurrence_binding_mismatch"
    assert attempt.admitted_outcome.verifier_evidence == original.verifier_evidence


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["redo", "accept"])
async def test_default_main_rebuild_uses_real_failed_artifact_facts_to_decide(tmp_path, resolution):
    store = InMemorySessionStore()
    plan = json.dumps({"name": "artifact-goal", "tasks": [{
        "key": "write", "role": "writer", "execution_mode": "direct",
        "tools": ["artifact.write_text"],
        "expected_artifacts": ["report.md"],
    }]})
    first_provider = MockProvider(scripted=[
        ScriptedTurn(content=plan),
        ScriptedTurn(content='{"text":"artifact-not-delivered-194"}'),
    ])
    options = dict(
        env_file=None, session_store=store, artifact_root=tmp_path,
        max_decision_rounds=4, decision_rounds_threshold=0,
    )
    first = build_goal_runtime_bundle(provider=first_provider, **options)
    session = await first.agent.start_goal(GoalSpec(
        objective="Deliver report.md and decide from actual delivery checks",
        available_tools=("artifact.write_text",), expected_artifacts=("report.md",),
    ))
    member_driver = await first.agent._agent_for_session(session.id)
    stopped = await member_driver.run_session(session.id)
    assert stopped.kind is RuntimeDecisionKind.AWAIT_GATE
    assert stopped.gate_route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    before = await store.get(session.id)
    assert before.status is SessionStatus.WAITING_GATE
    old_attempt = before.nodes["write"].latest_attempt()
    proof = old_attempt.admitted_outcome.verifier_evidence[0]
    assert proof.proof_status is VerifierProofStatus.FAILED
    assert (proof.session_id, proof.node_key, proof.execution_id, proof.trace_id) == (
        before.id, "write", old_attempt.id, old_attempt.trace_id,
    )
    expected_facts = [fact.model_dump(mode="json") for fact in returned_node_facts(before)]
    assert expected_facts
    gate_id = before.nodes["write"].gates[-1].id
    del first, member_driver

    response = {"resolution": resolution}
    if resolution == "accept":
        response["accepted_checks"] = ["verifier_feedback"]
    turns = [ScriptedTurn(content=json.dumps(response))]
    if resolution == "redo":
        turns.extend([
            ScriptedTurn(content="write the report", stop_reason=StopReason.TOOL_USE, tool_calls=(
                ToolCall(id="write-report", name="artifact.write_text", arguments={
                    "path": "report.md", "content": "newly delivered report",
                }),
            )),
            ScriptedTurn(content='{"text":"artifact-delivered-after-redo"}'),
        ])
    turns.append(ScriptedTurn(content='{"complete":true,"result_nodes":["write"]}'))
    next_provider = MockProvider(scripted=turns)
    rebuilt = build_goal_runtime_bundle(provider=next_provider, **options)
    assert rebuilt.agent._agents == {}
    result = await rebuilt.agent.run_session(session.id)
    assert result.kind is RuntimeDecisionKind.COMPLETE
    prompt = json.loads(next_provider.invocations[0]["messages"][0].content)
    assert prompt["goal"] == before.goal
    assert prompt["node_facts"] == expected_facts
    assert "artifact-not-delivered-194" in json.dumps(prompt)
    assert "missing expected artifact" in json.dumps(prompt)
    after = await store.get(session.id)
    assert after.status is SessionStatus.COMPLETED
    fact = next(item for item in after.decisions if item.gate_id == gate_id)
    assert fact.actor_kind is DecisionActorKind.ORCHESTRATOR
    assert fact.resolution is NodeResolution(resolution)
    assert after.decision_rounds_used == 3
    if resolution == "redo":
        assert (tmp_path / "report.md").read_text() == "newly delivered report"
        assert len(after.nodes["write"].attempts) == 2
        fresh = after.nodes["write"].latest_attempt().admitted_outcome.verifier_evidence[0]
        assert fresh.proof_status is VerifierProofStatus.PROVEN
        assert fresh.execution_id != proof.execution_id
        assert fresh.result_id != proof.result_id
    else:
        assert not (tmp_path / "report.md").exists()
        assert len(after.nodes["write"].attempts) == 1
        assert fact.accepted_checks == ("verifier_feedback",)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_ref", ["artifact.exists", "artifact.local_assets_contained"])
async def test_custom_gate_cannot_authorize_partial_current_occurrence_proof(tmp_path, missing_ref):
    from hydramind.control import (
        CheckCategory,
        CheckStatus,
        GateEvaluatorResult,
        GoalArtifactQualityContract,
    )
    from hydramind.orchestration import ArtifactContainmentVerifierRunner, CompositeVerifierRunner

    class PassingVerifierSlot(VerifierFeedbackEvaluator):
        async def evaluate(self, session, node, outcome):
            return GateEvaluatorResult(
                evaluator_ref=self.name,
                contract_ref=self.contract.ref,
                contract_version=self.contract.version,
                contract_digest=self.contract.digest,
                category=CheckCategory.DELIVERY,
                status=CheckStatus.PASSED,
                reason_code="custom_gate_ignored_proof_coverage",
                consumed_verifier_result_ids=tuple(item.result_id for item in outcome.verifier_evidence),
            )

    (tmp_path / "report.md").write_text("report", encoding="utf-8")
    contract = TaskContract(
        expected_artifacts=("report.md",), quality_contract=GoalArtifactQualityContract(),
    )
    config = {"task_contract": contract.model_dump(mode="json")}
    service = SessionService(InMemorySessionStore())
    raw_gate_results = []
    custom_registry = GateRegistry(
        (PassingVerifierSlot(),),
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    )

    async def custom_gate(session, node, outcome):
        result = await custom_registry.to_gate_fn()(session, node, outcome)
        raw_gate_results.append(result)
        return result

    control = ControlPlane(service, gate_fn=custom_gate)
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content="report done")]),
        control=control,
        workflow=WorkflowBlueprint(name="partial-proof", nodes=(WorkflowNodeSpec(
            key="write", role="writer", config=config,
            gate_policy=BUILTIN_REQUIRED_GATE_POLICY,
        ),)),
        verifier_runner=CompositeVerifierRunner((
            TaskContractVerifierRunner(tmp_path), ArtifactContainmentVerifierRunner(tmp_path),
        )),
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    attempt = await control.open_node_execution(
        session.id, "write", harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE, trace_id="partial-proof-trace",
    )
    complete = await agent._invoke_for_node(
        session=await service.get_session(session.id), node_key="write", agent_role="writer",
        node_config=config, execution_id=attempt.id, trace_id=attempt.trace_id,
    )
    assert len(complete.verifier_evidence) == 2
    assert all(item.proof_status is VerifierProofStatus.PROVEN for item in complete.verifier_evidence)
    partial = tuple(item for item in complete.verifier_evidence if item.evaluator_ref != missing_ref)
    assert len(partial) == 1
    submitted = complete.model_copy(update={
        "report": complete.report.model_copy(update={"verifier_results": partial}),
        "verifier_evidence": partial,
    })
    decision = await control.consume_execution_outcome(session.id, submitted)
    assert raw_gate_results[0].disposition.value == "authorize_proposal"
    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate_route is GateRoute.UNVERIFIABLE
    stored = await service.get_session(session.id)
    committed = stored.nodes["write"].latest_attempt().committed_gate_result
    fact = next(item for item in committed.evaluator_results if item.evaluator_ref == "verifier_occurrence")
    assert fact.status is CheckStatus.UNVERIFIABLE
    assert fact.reason_code == "verifier_occurrence_coverage_missing"
    assert fact.consumed_verifier_result_ids == (partial[0].result_id,)
    assert committed.consumed_verifier_evidence == partial
