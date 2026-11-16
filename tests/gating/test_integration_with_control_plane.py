"""End-to-end gate-registry integration with the typed outcome boundary."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from pydantic import BaseModel

from hydramind.control import (
    AgentReport,
    CheckCategory,
    CheckStatus,
    ControlPlane,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    GateEvaluatorResult,
    GatePolicyMode,
    HumanDecision,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    NodeState,
    NodeStatus,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import (
    GateContract,
    GateRegistry,
    SchemaCheckEvaluator,
)
from tests.gate_facts import FixedFactEvaluator


class _Required(BaseModel):
    title: str


def _policy(registry: GateRegistry) -> NodeGatePolicy:
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )


def _blueprint(policy: NodeGatePolicy) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="duo",
        nodes=(
            WorkflowNodeSpec(key="draft", role="writer", gate_policy=policy),
            WorkflowNodeSpec(
                key="publish",
                role="publisher",
                requires=("draft",),
                gate_policy=policy,
            ),
        ),
    )


async def _consume(
    plane: ControlPlane,
    session_id: str,
    *,
    node_key: str,
    output: dict,
):
    execution = await plane.open_node_execution(
        session_id,
        node_key,
        harness_id="gating-integration-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id=f"trace-{node_key}",
    )
    assert execution.node_spec_snapshot is not None
    report = AgentReport(
        node_key=node_key,
        agent_id=execution.node_spec_snapshot.role,
        harness_id="gating-integration-harness",
        execution_id=execution.id,
        trace_id=f"trace-{node_key}",
        output=output,
    )
    outcome = ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key=node_key,
        execution_id=execution.id,
        trace_id=f"trace-{node_key}",
        harness_id="gating-integration-harness",
        report=report,
        proposed_transitions=(
            ProposedStateTransition(
                node_key=node_key,
                kind=ProposedTransitionKind.COMPLETE,
            ),
        ),
    )
    return await plane.consume_execution_outcome(session_id, outcome)


@pytest.mark.asyncio
async def test_schema_pass_then_human_review_uses_one_bound_profile() -> None:
    registry = GateRegistry(
        (
            SchemaCheckEvaluator(GateContract(ref="schema"), _Required),
            FixedFactEvaluator(
                GateContract(
                    ref="final_review",
                    description="needs human ok",
                    applies_to_nodes=("publish",),
                )
            ),
        ),
        profile_ref="test.schema-and-review",
    )
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_blueprint(_policy(registry)), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())

    draft = await _consume(
        plane,
        session.id,
        node_key="draft",
        output={"title": "valid draft"},
    )
    publish = await _consume(
        plane,
        session.id,
        node_key="publish",
        output={"title": "to publish"},
    )

    assert draft.kind is RuntimeDecisionKind.CONTINUE
    assert publish.kind is RuntimeDecisionKind.AWAIT_GATE
    assert publish.gate is not None
    assert publish.gate.name == "review_check:final_review"
    assert (await service.get_session(session.id)).status is SessionStatus.WAITING_GATE

    approval = await plane.submit_decision(
        session.id,
        HumanDecision(
            gate_id=publish.gate.id,
            resolution=NodeResolution.ACCEPT,
            accepted_checks=("review_check:final_review",),
            actor="reviewer-1",
        ),
    )
    final = await service.get_session(session.id)
    assert approval.kind is RuntimeDecisionKind.CONTINUE
    assert final.status is SessionStatus.RUNNING
    assert final.nodes["publish"].status is NodeStatus.COMPLETED


@pytest.mark.asyncio
async def test_schema_failure_persists_typed_feedback_then_revises() -> None:
    registry = GateRegistry(
        (SchemaCheckEvaluator(GateContract(ref="schema"), _Required),),
        profile_ref="test.schema",
    )
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(_blueprint(_policy(registry)), orchestration=SessionOrchestration.DECLARED)
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())

    bad = await _consume(plane, session.id, node_key="draft", output={})

    assert bad.kind is RuntimeDecisionKind.AWAIT_GATE
    assert bad.gate is not None
    schema_result = bad.gate.result.evaluator_results[-1]
    assert schema_result.feedback[0].message == "_Required validation failed"

    revised = await plane.submit_decision(
        session.id,
        HumanDecision(gate_id=bad.gate.id, resolution=NodeResolution.REDO, actor="reviewer"),
    )
    stored = await service.get_session(session.id)
    assert revised.kind is RuntimeDecisionKind.CONTINUE
    assert stored.nodes["draft"].status is NodeStatus.QUEUED
    assert stored.status is SessionStatus.RUNNING


@dataclass(frozen=True)
class _CoordinatorSummaryEvaluator:
    name: str = "coordinator_summary"
    contract: GateContract = field(
        default_factory=lambda: GateContract(
            ref="test.coordinator-summary",
            category=CheckCategory.LEGALITY,
        )
    )

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session, node
        aggregation = outcome.report.output.get("mas_team", {}).get("aggregation", {})
        has_summary = not (
            aggregation.get("strategy") == "coordinator_summary"
            and not aggregation.get("summary")
        )
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=CheckCategory.LEGALITY,
            status=CheckStatus.PASSED if has_summary else CheckStatus.FAILED,
            reason_code="summary_present" if has_summary else "summary_missing",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("summary", "expected_kind"),
    [("", RuntimeDecisionKind.FAIL), ("final", RuntimeDecisionKind.CONTINUE)],
)
async def test_coordinator_arbitration_is_gate_authorized(
    summary: str,
    expected_kind: RuntimeDecisionKind,
) -> None:
    registry = GateRegistry(
        (_CoordinatorSummaryEvaluator(),),
        profile_ref="test.coordinator-profile",
    )
    service = SessionService(InMemorySessionStore())
    session = await service.create_session(
        WorkflowBlueprint(
            name="team",
            nodes=(
                WorkflowNodeSpec(
                    key="collaborate",
                    role="coordinator",
                    gate_policy=_policy(registry),
                ),
            ),
        ),
        orchestration=SessionOrchestration.DECLARED,
    )
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())

    decision = await _consume(
        plane,
        session.id,
        node_key="collaborate",
        output={
            "mas_team": {
                "aggregation": {
                    "strategy": "coordinator_summary",
                    "summary": summary,
                }
            }
        },
    )

    assert decision.kind is expected_kind
