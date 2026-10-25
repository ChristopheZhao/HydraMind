"""ControlPlane integration tests — gate/apply loop end-to-end."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib.util import find_spec

import pytest

import hydramind.control as control_api
import hydramind.control.control_decisions as control_decisions_module
import hydramind.control.control_plane as control_plane_module
import hydramind.control.session_service as session_service_module
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    AgentReport,
    ArtifactVerificationEvidence,
    AttemptStatus,
    CheckCategory,
    CheckStatus,
    CommittedNodeTransitionRef,
    ControlPlane,
    DecisionRefusedError,
    EffectRequestScope,
    EffectRequestStatus,
    EpisodeAdmissionError,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    FailureCategory,
    FeedbackRecord,
    GateDisposition,
    GateEvaluatorResult,
    GatePolicyMode,
    GateResult,
    HumanDecision,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    NodeState,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecision,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    SessionStoreConflictError,
    SessionTransitionKind,
    SessionTransitionProposal,
    ToolExecutionStatus,
    VerifierProofStatus,
    VerifierResult,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
)
from hydramind.control.states import SessionOrchestration
from hydramind.control.verifier_contracts import expected_verifier_profile
from hydramind.gating import (
    GateContract,
    GateRegistry,
    VerifierFeedbackEvaluator,
)


def test_control_apply_boundary_is_internal() -> None:
    assert find_spec("hydramind.control.control_apply") is None
    # G2: the GateDecision facade retired; ControlPlane.submit_decision is the entry.
    assert find_spec("hydramind.control.control_gate_decisions") is None
    assert not hasattr(ControlPlane, "apply_decision")
    assert not hasattr(ControlPlane, "_apply_node_intent")
    assert not hasattr(ControlPlane, "_apply_workflow_revision_intent")
    assert "ApplyIntent" not in control_api.__all__
    assert "control_apply" not in control_api.__all__
    assert "control_decisions" not in control_api.__all__
    assert "control_gate_decisions" not in control_api.__all__
    assert control_plane_module.RuntimeDecision is control_decisions_module.RuntimeDecision
    assert control_plane_module.RuntimeDecisionKind is control_decisions_module.RuntimeDecisionKind


def _single_node_blueprint(
    gate_policy: NodeGatePolicy = BUILTIN_NO_GATE_POLICY,
) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="lonely",
        nodes=(
            WorkflowNodeSpec(
                key="only",
                role="solo",
                gate_policy=gate_policy,
            ),
        ),
    )


def _two_node_blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="duo",
        nodes=(
            WorkflowNodeSpec(
                key="a",
                role="planner",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="b",
                role="writer",
                requires=("a",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _session_completion_proposal(
    session: RuntimeSession,
    *,
    result_nodes: tuple[str, ...] | None = None,
) -> SessionTransitionProposal:
    refs: list[CommittedNodeTransitionRef] = []
    for spec in session.workflow_blueprint.nodes:
        attempt = session.nodes[spec.key].latest_attempt()
        assert attempt is not None
        assert attempt.admitted_outcome_digest is not None
        assert attempt.committed_gate_result is not None
        assert attempt.transition_authorizations
        refs.append(
            CommittedNodeTransitionRef(
                node_key=spec.key,
                execution_id=attempt.id,
                outcome_digest=attempt.admitted_outcome_digest,
                gate_result_id=attempt.committed_gate_result.id,
                transition_authorization_digest=(
                    attempt.transition_authorizations[-1].digest
                ),
            )
        )
    return SessionTransitionProposal(
        session_id=session.id,
        kind=SessionTransitionKind.COMPLETE,
        workflow_version=session.workflow_version,
        workflow_digest=session.workflow_digest,
        committed_nodes=tuple(refs),
        result_nodes=(
            result_nodes
            if result_nodes is not None
            else (session.workflow_blueprint.nodes[-1].key,)
        ),
    )


@pytest.fixture
async def setup() -> tuple[SessionService, RuntimeSession]:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_single_node_blueprint(), orchestration=SessionOrchestration.DECLARED)
    return service, session


@pytest.mark.asyncio
async def test_node_apply_records_completion_without_completing_session(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    """Control RECORDS node completion; it does NOT auto-complete the session.

    Completing the LAST node via control alone leaves the session non-terminal
    (RUNNING). Only the explicit orchestrator-driven record transitions it to
    COMPLETED (ADR-0008).
    """
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    decision = await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1", output={"result": "ok"}),
    )
    # Control records node completion only — no session-terminal decision.
    assert decision.kind is RuntimeDecisionKind.CONTINUE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.RUNNING
    assert s.nodes["only"].status is NodeStatus.COMPLETED

    # The orchestrator-driven record is the only path to COMPLETED.
    proposal = _session_completion_proposal(s, result_nodes=("only",))
    recorded = await plane.consume_session_transition_proposal(
        session.id,
        proposal,
    )
    assert recorded.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED
    # O7: Control derives the summary from the named result nodes' outputs.
    assert s.summary_output == {"only": s.nodes["only"].latest_attempt().output}


@pytest.mark.asyncio
async def test_session_transition_rejects_stale_workflow_and_refs_without_pollution(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1"),
    )
    running = await service.get_session(session.id)
    valid = _session_completion_proposal(running)
    bad_ref = valid.committed_nodes[0].model_copy(
        update={"gate_result_id": "gate-result-forged"}
    )
    invalid_proposals = (
        valid.model_copy(update={"workflow_version": "stale-version"}),
        valid.model_copy(update={"committed_nodes": (bad_ref,)}),
    )

    for invalid in invalid_proposals:
        before = (await service.get_session(session.id)).model_dump(mode="json")
        with pytest.raises(
            session_service_module.InvalidTransitionError,
            match=r"stale or mismatched|does not exactly cover",
        ):
            await plane.consume_session_transition_proposal(session.id, invalid)
        after = (await service.get_session(session.id)).model_dump(mode="json")
        assert after == before


@pytest.mark.asyncio
async def test_session_transition_store_failure_is_zero_pollution(
    setup: tuple[SessionService, RuntimeSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1"),
    )
    running = await service.get_session(session.id)
    proposal = _session_completion_proposal(running)
    before = running.model_dump(mode="json")
    put_calls = 0

    async def fail_commit(*args: object, **kwargs: object) -> None:
        nonlocal put_calls
        del args, kwargs
        put_calls += 1
        raise RuntimeError("injected session commit failure")

    monkeypatch.setattr(service._sessions, "put", fail_commit)
    with pytest.raises(RuntimeError, match="injected session commit failure"):
        await plane.consume_session_transition_proposal(session.id, proposal)

    stored = await service.get_session(session.id)
    assert stored.model_dump(mode="json") == before
    assert stored.status is SessionStatus.RUNNING
    assert stored.committed_session_transition is None
    assert put_calls == 1


@pytest.mark.asyncio
async def test_session_transition_duplicate_is_idempotent(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1"),
    )
    running = await service.get_session(session.id)
    proposal = _session_completion_proposal(running, result_nodes=("only",))

    await plane.consume_session_transition_proposal(session.id, proposal)
    after_first = await service.get_session(session.id)
    first_version = after_first.version
    first_commit = after_first.committed_session_transition
    assert first_commit is not None

    await plane.consume_session_transition_proposal(session.id, proposal)
    duplicate = await service.get_session(session.id)
    assert duplicate.version == first_version
    assert duplicate.committed_session_transition == first_commit
    assert duplicate.summary_output == after_first.summary_output
    assert set(duplicate.summary_output) == {"only"}


@pytest.mark.asyncio
async def test_s3_red_missing_gate_cannot_implicitly_complete_node(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    """WP0 RED: an absent gate callable is not transition authorization."""

    service, session = setup
    plane = ControlPlane(service)

    await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1", output={"result": "ok"}),
    )
    stored = await service.get_session(session.id)
    assert stored.nodes["only"].status is not NodeStatus.COMPLETED


def _no_gate_fn():
    return GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()


class _StaticGateEvaluator:
    def __init__(
        self,
        *,
        name: str,
        status: CheckStatus,
        category: CheckCategory = CheckCategory.DELIVERY,
    ) -> None:
        self.name = name
        self.status = status
        self.contract = GateContract(ref=f"test.gate.{name}", category=category)

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session, node, outcome
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=self.contract.category,
            status=self.status,
            reason_code=f"test_{self.contract.category.value}_{self.status.value}",
        )


def _policy_for(registry: GateRegistry) -> NodeGatePolicy:
    profile = registry.profile
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=profile.ref,
        profile_version=profile.version,
        profile_digest=profile.digest,
    )


async def _gated_setup(
    *,
    name: str,
    status: CheckStatus,
    category: CheckCategory = CheckCategory.DELIVERY,
) -> tuple[SessionService, RuntimeSession, ControlPlane]:
    service = SessionService(InMemorySessionStore())
    registry = GateRegistry(
        [_StaticGateEvaluator(name=name, status=status, category=category)],
        profile_ref=f"test.gate-profile.{name}",
    )
    session = await service.create_session(
        _single_node_blueprint(_policy_for(registry)),
        orchestration=SessionOrchestration.DECLARED,
    )
    return service, session, ControlPlane(service, gate_fn=registry.to_gate_fn())

@pytest.mark.asyncio
async def test_s3_red_required_verifier_without_provenance_is_non_authorizing() -> None:
    """WP0 RED: incomplete/degraded proof cannot authorize task completion."""

    service = SessionService(InMemorySessionStore())
    session = await service.create_session(
        WorkflowBlueprint(
            name="s3-required-verifier",
            nodes=(
                WorkflowNodeSpec(
                    key="only",
                    role="solo",
                    gate_policy=BUILTIN_REQUIRED_GATE_POLICY,
                    config={
                        "task_contract": {
                            "objective": "produce a proven result",
                            "expected_artifacts": ["report.md"],
                        }
                    },
                ),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    plane = ControlPlane(
        service,
        gate_fn=GateRegistry(
            [VerifierFeedbackEvaluator()],
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    profile = expected_verifier_profile("artifact.exists")
    assert profile is not None

    execution = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-control-test",
    )

    await _consume_report(
        plane,
        session.id,
        AgentReport(
            node_key="only",
            agent_id="agent-1",
            output={"result": "unproven"},
            verifier_results=(
                VerifierResult(
                    session_id=session.id,
                    node_key="only",
                    execution_id=execution.id,
                    trace_id="trace-control-test",
                    evaluator_ref="artifact.exists",
                    evaluator_profile_ref=profile[0],
                    evaluator_profile_version=profile[1],
                    evaluator_profile_digest=profile[2],
                    task_contract_ref="workflow://forged/task-contract",
                    task_contract_digest="sha256:" + "0" * 64,
                    proof_status=VerifierProofStatus.DEGRADED,
                    artifact_refs=("report.md",),
                    artifact_evidence=ArtifactVerificationEvidence(
                        source_artifact_available=False,
                    ),
                ),
            ),
        ),
        execution_id=execution.id,
    )

    stored = await service.get_session(session.id)
    assert stored.nodes["only"].status is not NodeStatus.COMPLETED


async def _episode_for_report(
    plane: ControlPlane,
    session_id: str,
    report: AgentReport,
    *,
    harness_id: str = "control-test-harness",
    lease_mode: ExecutionLeaseMode = ExecutionLeaseMode.NO_LEASE,
    execution_id: str | None = None,
    trace_id: str = "trace-control-test",
    lease_token: str | None = None,
) -> ExecutionEpisodeOutcome:
    if execution_id is None:
        execution = await plane.open_node_execution(
            session_id,
            report.node_key,
            harness_id=harness_id,
            lease_mode=lease_mode,
            trace_id=trace_id,
        )
        execution_id = execution.id
    canonical_report = report.model_copy(
        update={
            "harness_id": harness_id,
            "execution_id": execution_id,
            "trace_id": trace_id,
            "lease_token": lease_token,
        }
    )
    failure = (
        FailureCategory.UNKNOWN
        if canonical_report.error is not None
        else (
            FailureCategory.VERIFICATION_FAILED
            if any(
                item.proof_status is VerifierProofStatus.FAILED
                for item in canonical_report.verifier_results
            )
            else FailureCategory.NONE
        )
    )
    return ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key=canonical_report.node_key,
        execution_id=execution_id,
        trace_id=trace_id,
        harness_id=harness_id,
        lease_token=lease_token,
        report=canonical_report,
        failure=failure,
        verifier_evidence=canonical_report.verifier_results,
        proposed_transitions=(
            ProposedStateTransition(
                node_key=canonical_report.node_key,
                kind=(
                    ProposedTransitionKind.COMPLETE
                    if failure is FailureCategory.NONE
                    else ProposedTransitionKind.FAIL
                ),
            ),
        ),
    )


async def _consume_report(
    plane: ControlPlane,
    session_id: str,
    report: AgentReport,
    *,
    execution_id: str | None = None,
) -> RuntimeDecision:
    outcome = await _episode_for_report(plane, session_id, report, execution_id=execution_id)
    return await plane.consume_execution_outcome(session_id, outcome)

@pytest.mark.asyncio
async def test_s3_red_gate_decision_and_transition_are_one_commit(
    setup: tuple[SessionService, RuntimeSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WP0 RED: apply failure must not leave a committed gate decision behind."""

    service, session = setup
    plane = ControlPlane(service)
    pending = await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1", output={"result": "ok"}),
    )
    assert pending.gate is not None
    before = (await service.get_session(session.id)).model_dump(mode="json")

    put_calls = 0

    async def fail_commit(*args: object, **kwargs: object) -> None:
        nonlocal put_calls
        del args, kwargs
        put_calls += 1
        raise RuntimeError("injected apply failure")

    monkeypatch.setattr(service._sessions, "put", fail_commit)
    with pytest.raises(RuntimeError, match="injected apply failure"):
        # The missing gate callable is unverifiable (R2): redo is admissible.
        await plane.submit_decision(
            session.id,
            HumanDecision(
                gate_id=pending.gate.id,
                resolution=NodeResolution.REDO,
                actor="reviewer",
            ),
        )

    after = (await service.get_session(session.id)).model_dump(mode="json")
    assert after == before
    assert put_calls == 1


@pytest.mark.asyncio
async def test_gate_evaluation_is_bound_to_exact_session_version(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    no_gate = _no_gate_fn()

    async def gate_with_concurrent_drift(
        snapshot: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateResult:
        result = await no_gate(snapshot, node, outcome)
        await service.update_session_metadata(
            session.id,
            {"concurrent_update": True},
        )
        return result

    plane = ControlPlane(service, gate_fn=gate_with_concurrent_drift)
    outcome = await _episode_for_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1", output={"result": "ok"}),
    )

    with pytest.raises(SessionStoreConflictError, match="changed after gate evaluation"):
        await plane.consume_execution_outcome(session.id, outcome)

    stored = await service.get_session(session.id)
    attempt = stored.nodes["only"].latest_attempt()
    assert stored.metadata["concurrent_update"] is True
    assert stored.nodes["only"].status is NodeStatus.RUNNING
    assert attempt is not None
    assert attempt.status is AttemptStatus.RUNNING
    assert attempt.admitted_outcome is None
    assert attempt.admitted_outcome_digest is None
    assert attempt.committed_gate_result is None
    assert attempt.transition_authorizations == []
    assert stored.nodes["only"].gates == []


@pytest.mark.asyncio
async def test_cross_occurrence_gate_result_is_zero_pollution() -> None:
    service = SessionService(InMemorySessionStore())
    first = await service.create_session(_single_node_blueprint(), orchestration=SessionOrchestration.DECLARED)
    second = await service.create_session(_single_node_blueprint(), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    first_outcome = await _episode_for_report(
        plane,
        first.id,
        AgentReport(node_key="only", agent_id="first"),
        trace_id="trace-first",
    )
    second_outcome = await _episode_for_report(
        plane,
        second.id,
        AgentReport(node_key="only", agent_id="second"),
        trace_id="trace-second",
    )
    first_preview = await service.validate_execution_outcome(
        first.id,
        first_outcome,
    )
    second_preview = await service.validate_execution_outcome(
        second.id,
        second_outcome,
    )
    second_gate = await _no_gate_fn()(
        second_preview.session,
        second_preview.session.nodes["only"],
        second_preview.admission.snapshot,
    )
    before = (await service.get_session(first.id)).model_dump(mode="json")

    with pytest.raises(
        session_service_module.InvalidTransitionError,
        match="identity does not match",
    ):
        await service.commit_execution_outcome(
            first.id,
            first_preview.admission.snapshot,
            second_gate,
            expected_session_version=first_preview.session.version,
        )

    after = (await service.get_session(first.id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
async def test_active_execution_lease_requires_matching_report_token(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    execution = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-lease",
    )
    leased = await plane.grant_node_execution_lease(
        session.id,
        "only",
        execution.id,
        owner="worker-1",
        ttl_seconds=60,
    )

    with pytest.raises(EpisodeAdmissionError, match="requires a lease token"):
        outcome = await _episode_for_report(
            plane,
            session.id,
            AgentReport(node_key="only", agent_id="agent-1"),
            lease_mode=ExecutionLeaseMode.LEASED,
            execution_id=execution.id,
            trace_id="trace-lease",
        )
        await plane.consume_execution_outcome(session.id, outcome)

    with pytest.raises(EpisodeAdmissionError, match="mismatch"):
        outcome = await _episode_for_report(
            plane,
            session.id,
            AgentReport(node_key="only", agent_id="agent-1"),
            lease_mode=ExecutionLeaseMode.LEASED,
            execution_id=execution.id,
            trace_id="trace-lease",
            lease_token="wrong",
        )
        await plane.consume_execution_outcome(session.id, outcome)

    outcome = await _episode_for_report(
        plane,
        session.id,
        AgentReport(
            node_key="only",
            agent_id="agent-1",
            output={"result": "ok"},
        ),
        lease_mode=ExecutionLeaseMode.LEASED,
        execution_id=execution.id,
        trace_id="trace-lease",
        lease_token=leased.lease_token,
    )
    decision = await plane.consume_execution_outcome(session.id, outcome)

    assert decision.kind is RuntimeDecisionKind.CONTINUE
    s = await service.get_session(session.id)
    latest = s.nodes["only"].latest_attempt()
    assert latest is not None
    assert latest.lease_token is None
    assert latest.output["result"] == "ok"


@pytest.mark.asyncio
async def test_s3_red_unleased_execution_mismatch_is_zero_pollution(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    """WP0 RED: an unleased report for execution B cannot mutate execution A."""

    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    execution_a = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-execution-a",
    )
    before_session = await service.get_session(session.id)
    before = {
        "version": before_session.version,
        "session_status": before_session.status,
        "node": before_session.nodes["only"].model_dump(mode="json"),
    }

    report_b = AgentReport(
        node_key="only",
        agent_id="agent-1",
        harness_id="control-test-harness",
        execution_id="execution-b",
        trace_id="trace-execution-b",
        output={"wrong": True},
    )
    outcome_b = ExecutionEpisodeOutcome(
        session_id=session.id,
        node_key="only",
        execution_id="execution-b",
        trace_id="trace-execution-b",
        harness_id="control-test-harness",
        report=report_b,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="only",
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    with pytest.raises(EpisodeAdmissionError, match="not found"):
        await plane.consume_execution_outcome(session.id, outcome_b)

    after_session = await service.get_session(session.id)
    after = {
        "version": after_session.version,
        "session_status": after_session.status,
        "node": after_session.nodes["only"].model_dump(mode="json"),
    }
    assert execution_a.id == before["node"]["attempts"][0]["id"]
    assert after == before


@pytest.mark.asyncio
async def test_control_plane_records_effect_request_and_linked_tool_ledger(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    plane = ControlPlane(service)
    execution = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-tool",
    )

    request = await plane.prepare_effect_request(
        session.id,
        execution.id,
        tool_call_id="call-1",
        tool_name="image.generate",
        round_no=1,
        arguments={"prompt": "blue square"},
        trace_id="trace-tool",
        effect_scope=EffectRequestScope(
            risk_class="external_call",
            side_effect_class="external_request",
            idempotency_scope="external_provider",
        ),
    )
    await plane.mark_effect_request_dispatched(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
    )
    completed = await plane.complete_effect_request(
        session.id,
        request.request_id,
        execution_id=execution.id,
        tool_call_id="call-1",
        intent_digest=request.intent_digest,
        is_error=True,
        result_content='{"success": false}',
        result_preview={"content_preview": "provider rate limit"},
        content_length=42,
        error="provider rate limit",
    )

    stored = await service.get_session(session.id)
    ledger = stored.nodes["only"].latest_attempt().tool_executions
    assert completed.status is EffectRequestStatus.FAILED
    assert ledger[0].effect_request_id == request.request_id
    assert ledger[0].status is ToolExecutionStatus.FAILED
    assert ledger[0].is_error is True
    assert ledger[0].error == "provider rate limit"


@pytest.mark.asyncio
async def test_expired_execution_lease_rejects_late_report(
    setup: tuple[SessionService, RuntimeSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, session = setup
    plane = ControlPlane(service)
    opened_at = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(session_service_module, "_now", lambda: opened_at)
    execution = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id="trace-expired",
    )
    leased = await plane.grant_node_execution_lease(
        session.id,
        "only",
        execution.id,
        owner="worker-1",
        ttl_seconds=1,
    )

    monkeypatch.setattr(
        session_service_module,
        "_now",
        lambda: opened_at + timedelta(seconds=2),
    )
    with pytest.raises(EpisodeAdmissionError, match="lease expired"):
        outcome = await _episode_for_report(
            plane,
            session.id,
            AgentReport(
                node_key="only",
                agent_id="agent-1",
                output={"result": "late"},
            ),
            lease_mode=ExecutionLeaseMode.LEASED,
            execution_id=execution.id,
            trace_id="trace-expired",
            lease_token=leased.lease_token,
        )
        await plane.consume_execution_outcome(session.id, outcome)

    s = await service.get_session(session.id)
    latest = s.nodes["only"].latest_attempt()
    assert latest is not None
    assert latest.status is AttemptStatus.RUNNING
    assert s.nodes["only"].status is NodeStatus.RUNNING


@pytest.mark.asyncio
async def test_declared_delivery_failure_awaits_human() -> None:
    service, session, plane = await _gated_setup(
        name="manual_review",
        status=CheckStatus.FAILED,
    )
    decision = await _consume_report(
        plane,
        session.id, AgentReport(node_key="only", agent_id="agent-1")
    )
    assert decision.kind is RuntimeDecisionKind.AWAIT_GATE
    assert decision.gate is not None
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.WAITING_GATE
    assert s.nodes["only"].status is NodeStatus.PENDING_GATE
    recorded = s.nodes["only"].latest_gate()
    assert recorded is not None
    assert recorded.result.disposition is GateDisposition.SAFETY_HALT
    assert recorded.result.proposal.kind is ProposedTransitionKind.COMPLETE


@pytest.mark.asyncio
async def test_gate_pass_advances_node() -> None:
    _, session, plane = await _gated_setup(
        name="ok",
        status=CheckStatus.PASSED,
    )
    decision = await _consume_report(
        plane,
        session.id, AgentReport(node_key="only", agent_id="agent-1", output={"x": 1})
    )
    # Gate PASS records node completion; session completion is the orchestrator's.
    assert decision.kind is RuntimeDecisionKind.CONTINUE
    assert decision.node_status is NodeStatus.COMPLETED


@pytest.mark.asyncio
async def test_gate_block_fails_session() -> None:
    service, session, plane = await _gated_setup(
        name="policy",
        status=CheckStatus.FAILED,
        category=CheckCategory.LEGALITY,
    )
    decision = await _consume_report(
        plane,
        session.id, AgentReport(node_key="only", agent_id="agent-1")
    )
    assert decision.kind is RuntimeDecisionKind.FAIL
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.FAILED


@pytest.mark.asyncio
async def test_submit_decision_redo_returns_node_to_queued() -> None:
    service, session, plane = await _gated_setup(
        name="rev",
        status=CheckStatus.FAILED,
    )
    first = await _consume_report(
        plane,
        session.id, AgentReport(node_key="only", agent_id="agent-1")
    )
    assert first.kind is RuntimeDecisionKind.AWAIT_GATE
    assert first.gate is not None

    second = await plane.submit_decision(
        session.id,
        HumanDecision(gate_id=first.gate.id, resolution=NodeResolution.REDO, actor="reviewer"),
    )
    assert second.kind is RuntimeDecisionKind.CONTINUE
    s = await service.get_session(session.id)
    assert s.nodes["only"].status is NodeStatus.QUEUED
    assert s.status is SessionStatus.RUNNING
    latest = s.nodes["only"].latest_attempt()
    assert latest is not None
    assert latest.status is AttemptStatus.ABORTED
    assert latest.error == "gate rev resolved redo"
    assert second.session_status is SessionStatus.RUNNING
    assert second.decision_id == s.decisions[-1].id


@pytest.mark.asyncio
async def test_gate_decision_is_idempotent_and_conflicts_fail_closed() -> None:
    service, session, plane = await _gated_setup(
        name="stable_decision",
        status=CheckStatus.FAILED,
    )
    pending = await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1"),
    )
    assert pending.gate is not None
    decision = HumanDecision(
        decision_id="dec-stable",
        gate_id=pending.gate.id,
        resolution=NodeResolution.ACCEPT,
        accepted_checks=("stable_decision",),
        actor="reviewer",
    )

    first = await plane.submit_decision(session.id, decision)
    after_first = await service.get_session(session.id)
    first_version = after_first.version
    first_snapshot = after_first.model_dump(mode="json")
    assert first.duplicate is False
    assert [fact.id for fact in after_first.decisions] == ["dec-stable"]

    again = await plane.submit_decision(session.id, decision)
    duplicate = await service.get_session(session.id)
    assert again.duplicate is True
    assert again.decision_id == "dec-stable"
    assert duplicate.version == first_version
    assert duplicate.model_dump(mode="json") == first_snapshot

    # G2: a conflicting resubmission is a typed refusal, not a transition error.
    with pytest.raises(DecisionRefusedError, match="already submitted with different content"):
        await plane.submit_decision(
            session.id,
            decision.model_copy(
                update={"resolution": NodeResolution.FAIL_SESSION, "accepted_checks": ()}
            ),
        )
    with pytest.raises(DecisionRefusedError, match="gate already has a decision"):
        await plane.submit_decision(
            session.id,
            HumanDecision(
                gate_id=pending.gate.id,
                resolution=NodeResolution.ACCEPT,
                accepted_checks=("stable_decision",),
                actor="reviewer",
            ),
        )

    after_conflicts = await service.get_session(session.id)
    assert after_conflicts.version == first_version
    assert after_conflicts.model_dump(mode="json") == first_snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("proposal_kind", "expected_node", "expected_session", "expected_attempt"),
    (
        (
            ProposedTransitionKind.FAIL,
            NodeStatus.FAILED,
            SessionStatus.FAILED,
            AttemptStatus.FAILED,
        ),
        (
            ProposedTransitionKind.REQUEUE,
            NodeStatus.QUEUED,
            SessionStatus.RUNNING,
            AttemptStatus.ABORTED,
        ),
    ),
)
async def test_approve_executes_original_non_complete_proposal(
    proposal_kind: ProposedTransitionKind,
    expected_node: NodeStatus,
    expected_session: SessionStatus,
    expected_attempt: AttemptStatus,
) -> None:
    service, session, plane = await _gated_setup(
        name=f"approve_{proposal_kind.value}",
        status=CheckStatus.FAILED,
    )
    execution = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id=f"trace-{proposal_kind.value}",
    )
    report = AgentReport(
        node_key="only",
        agent_id="agent-1",
        harness_id="control-test-harness",
        execution_id=execution.id,
        trace_id=f"trace-{proposal_kind.value}",
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session.id,
        node_key="only",
        execution_id=execution.id,
        trace_id=f"trace-{proposal_kind.value}",
        harness_id="control-test-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key="only",
                kind=proposal_kind,
                reason=f"original {proposal_kind.value} proposal",
            ),
        ),
    )
    pending = await plane.consume_execution_outcome(session.id, outcome)
    assert pending.gate is not None

    await plane.submit_decision(
        session.id,
        HumanDecision(
            gate_id=pending.gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=(f"approve_{proposal_kind.value}",),
            actor="reviewer",
        ),
    )

    stored = await service.get_session(session.id)
    attempt = stored.nodes["only"].latest_attempt()
    assert stored.nodes["only"].status is expected_node
    assert stored.status is expected_session
    assert attempt is not None
    assert attempt.status is expected_attempt
    assert attempt.error == f"original {proposal_kind.value} proposal"


@pytest.mark.asyncio
async def test_submit_decision_accept_records_node_but_not_session_completion() -> None:
    """Accepting the final gate via submit_decision does NOT auto-complete the
    session — control records the node-level completion only; the orchestrator
    records session completion (ADR-0008)."""
    service, session, plane = await _gated_setup(
        name="approve_me",
        status=CheckStatus.FAILED,
    )
    first = await _consume_report(
        plane,
        session.id, AgentReport(node_key="only", agent_id="agent-1")
    )
    assert first.gate is not None

    final = await plane.submit_decision(
        session.id,
        HumanDecision(
            gate_id=first.gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=("approve_me",),
            actor="reviewer",
        ),
    )
    assert final.kind is RuntimeDecisionKind.CONTINUE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.RUNNING
    assert s.nodes["only"].status is NodeStatus.COMPLETED

    recorded = await plane.consume_session_transition_proposal(
        session.id,
        _session_completion_proposal(s),
    )
    assert recorded.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_agent_error_fails_session(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    decision = await _consume_report(
        plane,
        session.id,
        AgentReport(node_key="only", agent_id="agent-1", error="LLM refused"),
    )
    assert decision.kind is RuntimeDecisionKind.FAIL
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.FAILED
    assert s.error_message == "LLM refused"


@pytest.mark.asyncio
async def test_multi_node_session_waits_for_all_nodes() -> None:
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_two_node_blueprint(), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=_no_gate_fn())

    first = await _consume_report(
        plane,
        session.id, AgentReport(node_key="a", agent_id="planner")
    )
    assert first.kind is RuntimeDecisionKind.CONTINUE  # 'b' still queued
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.RUNNING
    assert s.nodes["a"].status is NodeStatus.COMPLETED
    assert s.nodes["b"].status is NodeStatus.QUEUED

    second = await _consume_report(
        plane,
        session.id, AgentReport(node_key="b", agent_id="writer")
    )
    # Last node completion is recorded; the session stays RUNNING until the
    # orchestrator records completion.
    assert second.kind is RuntimeDecisionKind.CONTINUE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.RUNNING
    assert s.nodes["b"].status is NodeStatus.COMPLETED

    recorded = await plane.consume_session_transition_proposal(
        session.id,
        _session_completion_proposal(s),
    )
    assert recorded.kind is RuntimeDecisionKind.COMPLETE
    s = await service.get_session(session.id)
    assert s.status is SessionStatus.COMPLETED


def test_episode_apply_deriver_and_caller_authorization_are_removed() -> None:
    assert "ApplyIntent" not in control_api.__all__
    assert "ApplyIntentKind" not in control_api.__all__
    assert "ApplyDeriver" not in control_plane_module.__all__


@pytest.mark.asyncio
async def test_agent_report_persists_verifier_feedback(
    setup: tuple[SessionService, RuntimeSession],
) -> None:
    service, session = setup
    plane = ControlPlane(service, gate_fn=_no_gate_fn())
    profile = expected_verifier_profile("task_contract.provenance")
    assert profile is not None

    execution = await plane.open_node_execution(
        session.id,
        "only",
        harness_id="control-test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-control-test",
    )

    await _consume_report(
        plane,
        session.id,
        AgentReport(
            node_key="only",
            agent_id="agent",
            output={"answer": "ok"},
            verifier_results=(
                VerifierResult(
                    session_id=session.id,
                    node_key="only",
                    execution_id=execution.id,
                    trace_id="trace-control-test",
                    evaluator_ref="task_contract.provenance",
                    evaluator_profile_ref=profile[0],
                    evaluator_profile_version=profile[1],
                    evaluator_profile_digest=profile[2],
                    task_contract_ref="workflow://test/task-contract",
                    task_contract_digest="sha256:" + "1" * 64,
                    proof_status=VerifierProofStatus.NOT_PROVEN,
                    evidence_refs=("artifacts/report.md",),
                ),
            ),
            feedback=(
                FeedbackRecord(
                    source="verifier",
                    message="delivery artifact is present",
                    target_node_key="only",
                ),
            ),
        ),
        execution_id=execution.id,
    )

    s = await service.get_session(session.id)
    output = s.nodes["only"].latest_attempt().output
    assert output["answer"] == "ok"
    assert (
        output["_verifier_results"][0]["evaluator_ref"]
        == "task_contract.provenance"
    )
    assert output["_verifier_results"][0]["proof_status"] == "not_proven"
    assert output["_feedback"][0]["message"] == "delivery artifact is present"


@pytest.mark.asyncio
async def test_control_plane_applies_workflow_revision() -> None:
    service = SessionService(InMemorySessionStore())
    current = _two_node_blueprint()
    session = await service.create_session(current, orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=_no_gate_fn())

    await _consume_report(
        plane,
        session.id, AgentReport(node_key="a", agent_id="planner", output={"v": 1})
    )
    revised = WorkflowBlueprint(
        name="duo",
        nodes=(
            WorkflowNodeSpec(
                key="a",
                role="planner",
                description="v2",
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="b",
                role="writer",
                requires=("a",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
            WorkflowNodeSpec(
                key="c",
                role="reviewer",
                requires=("b",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )

    updated = await plane.apply_workflow_revision(
        session.id,
        WorkflowRevision(
            expected_base_digest=session.workflow_digest,
            revised_blueprint=revised,
            reason="planner output invalidated",
            metadata={"plan_note": "version 2"},
        ),
    )

    assert set(updated.nodes) == {"a", "b", "c"}
    assert updated.nodes["a"].status is NodeStatus.QUEUED
    assert updated.nodes["b"].status is NodeStatus.QUEUED
    assert updated.nodes["c"].status is NodeStatus.QUEUED
    assert updated.nodes["a"].latest_attempt().output == {"v": 1}
    assert updated.metadata["workflow_revisions"][-1]["added_node_keys"] == ["c"]
