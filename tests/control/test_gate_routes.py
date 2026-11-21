"""ADR-0015 D2: Control's fixed route table over gate check facts."""

from __future__ import annotations

import itertools
from dataclasses import dataclass

import pytest

from hydramind.control import (
    AgentReport,
    CheckCategory,
    CheckStatus,
    ControlPlane,
    ExecutionEpisodeOutcome,
    ExecutionLeaseMode,
    GateEvaluatorResult,
    GatePolicyMode,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeState,
    ProposedStateTransition,
    ProposedTransitionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_routes import GateRoute, gate_route
from hydramind.control.states import SessionOrchestration
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.gating import EvaluatorContractError, GateContract, GateRegistry

L, D = CheckCategory.LEGALITY, CheckCategory.DELIVERY
PASSED, FAILED, UNVERIFIABLE = CheckStatus.PASSED, CheckStatus.FAILED, CheckStatus.UNVERIFIABLE
AUTONOMOUS, DECLARED = SessionOrchestration.AUTONOMOUS, SessionOrchestration.DECLARED


@dataclass(frozen=True)
class _Check:
    name: str
    contract: GateContract
    status: CheckStatus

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
            reason_code=f"test_{self.status.value}",
        )


def _registry(*checks: tuple[CheckCategory, CheckStatus]) -> GateRegistry:
    return GateRegistry(
        [
            _Check(f"check-{index}", GateContract(ref=f"test.check-{index}", category=category), status)
            for index, (category, status) in enumerate(checks)
        ],
        profile_ref="test.route-profile",
    )


def _policy(registry: GateRegistry) -> NodeGatePolicy:
    return NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )


def _session(policy: NodeGatePolicy, orchestration: SessionOrchestration) -> RuntimeSession:
    blueprint = WorkflowBlueprint(
        name="routes",
        nodes=(WorkflowNodeSpec(key="node", role="test", gate_policy=policy),),
    )
    return RuntimeSession(
        runtime_format="node-execution-1",
        id="session-routes",
        workflow_name=blueprint.name,
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
        nodes={"node": NodeState(key="node")},
        status=SessionStatus.RUNNING,
        orchestration=orchestration,
    )


def _outcome(session_id: str = "session-routes", **report: object) -> ExecutionEpisodeOutcome:
    return ExecutionEpisodeOutcome(
        session_id=session_id,
        node_key="node",
        execution_id="execution-routes",
        trace_id="trace-routes",
        harness_id="test-harness",
        report=AgentReport(
            node_key="node",
            agent_id="test-agent",
            harness_id="test-harness",
            execution_id="execution-routes",
            trace_id="trace-routes",
            **report,  # type: ignore[arg-type]
        ),
        proposed_transitions=(
            ProposedStateTransition(node_key="node", kind=ProposedTransitionKind.COMPLETE),
        ),
    )


async def _route(
    checks: tuple[tuple[CheckCategory, CheckStatus], ...],
    orchestration: SessionOrchestration,
) -> GateRoute:
    registry = _registry(*checks)
    session = _session(_policy(registry), orchestration)
    result = await registry.to_gate_fn()(session, session.nodes["node"], _outcome())
    return gate_route(result, orchestration)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("checks", "orchestration", "expected"),
    [
        (((L, FAILED),), AUTONOMOUS, GateRoute.LEGALITY_FAILED),
        (((L, FAILED), (D, FAILED)), AUTONOMOUS, GateRoute.LEGALITY_FAILED),
        (((L, FAILED), (D, UNVERIFIABLE)), DECLARED, GateRoute.LEGALITY_FAILED),
        (((D, UNVERIFIABLE),), AUTONOMOUS, GateRoute.UNVERIFIABLE),
        (((L, UNVERIFIABLE),), DECLARED, GateRoute.UNVERIFIABLE),
        (((D, UNVERIFIABLE), (D, FAILED)), AUTONOMOUS, GateRoute.UNVERIFIABLE),
        (((D, UNVERIFIABLE), (D, FAILED)), DECLARED, GateRoute.UNVERIFIABLE),
        (((D, FAILED),), AUTONOMOUS, GateRoute.DELIVERY_FAILED_AUTONOMOUS),
        (((D, FAILED), (D, PASSED)), AUTONOMOUS, GateRoute.DELIVERY_FAILED_AUTONOMOUS),
        (((D, FAILED),), DECLARED, GateRoute.DELIVERY_FAILED_DECLARED),
        (((D, PASSED), (L, PASSED)), AUTONOMOUS, GateRoute.AUTHORIZED),
        (((D, PASSED),), DECLARED, GateRoute.AUTHORIZED),
    ],
)
async def test_route_rows_r1_to_r5_and_priority(
    checks: tuple[tuple[CheckCategory, CheckStatus], ...],
    orchestration: SessionOrchestration,
    expected: GateRoute,
) -> None:
    assert await _route(checks, orchestration) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("orchestration", [AUTONOMOUS, DECLARED])
@pytest.mark.parametrize(
    "checks",
    list(itertools.product(itertools.product((L, D), (PASSED, FAILED, UNVERIFIABLE)), repeat=2)),
)
async def test_route_is_first_matching_row_for_every_fact_combination(
    checks: tuple[tuple[CheckCategory, CheckStatus], ...],
    orchestration: SessionOrchestration,
) -> None:
    facts = set(checks)
    expected = (
        GateRoute.LEGALITY_FAILED
        if (L, FAILED) in facts
        else GateRoute.UNVERIFIABLE
        if any(status is UNVERIFIABLE for _category, status in facts)
        else GateRoute.DELIVERY_FAILED_AUTONOMOUS
        if (D, FAILED) in facts and orchestration is AUTONOMOUS
        else GateRoute.DELIVERY_FAILED_DECLARED
        if (D, FAILED) in facts
        else GateRoute.AUTHORIZED
    )
    assert await _route(checks, orchestration) is expected


class _Raising:
    name = "broken"
    contract = GateContract(ref="test.broken")

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        raise RuntimeError("evaluator defect")


class _ForgedCategory(_Raising):
    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        # A delivery contract reporting a legality failure breaks its contract.
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=L,
            status=FAILED,
            reason_code="forged",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("evaluator", "error", "match"),
    [
        (_Raising(), RuntimeError, "evaluator defect"),
        (_ForgedCategory(), EvaluatorContractError, "does not match its contract"),
    ],
)
async def test_evaluator_exception_leaves_no_gate_record_and_no_transition(
    evaluator: _Raising,
    error: type[Exception],
    match: str,
) -> None:
    # Negative 1 (ADR-0015 D6): not a NOT_PROVEN halt, a raised error; an
    # evaluator breaking its contract is the same kind of defect.
    registry = GateRegistry([evaluator], profile_ref="test.broken-profile")
    service = SessionService(InMemorySessionStore())
    created = await service.create_session(
        WorkflowBlueprint(
            name="broken",
            nodes=(WorkflowNodeSpec(key="node", role="test", gate_policy=_policy(registry)),),
        ),
        orchestration=DECLARED,
    )
    plane = ControlPlane(service, gate_fn=registry.to_gate_fn())
    execution = await plane.open_node_execution(
        created.id,
        "node",
        harness_id="test-harness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-routes",
    )
    before = (await service.get_session(created.id)).model_dump(mode="json")
    outcome = _outcome(created.id).model_copy(update={"execution_id": execution.id})
    outcome = outcome.model_copy(
        update={"report": outcome.report.model_copy(update={"execution_id": execution.id, "agent_id": "test"})}
    )

    with pytest.raises(error, match=match):
        await plane.consume_execution_outcome(created.id, outcome)

    after = await service.get_session(created.id)
    assert after.model_dump(mode="json") == before
    assert after.nodes["node"].gates == []
