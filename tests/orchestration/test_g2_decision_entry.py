"""G2: one submission entry limited by the stop's route row (ADR-0015 D2/D3)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from hydramind.control import (
    CheckStatus,
    ControlPlane,
    DecisionActorKind,
    DecisionRefusedError,
    Gate,
    GateRoute,
    GoalWorkflowProposal,
    HumanDecision,
    NodeResolution,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    RuntimeSession,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.gate_routes import allowed_dispositions, decision_refusal
from hydramind.orchestration.goal_repair import returned_node_facts
from tests.orchestration.test_goal_repair_runtime import (
    _autonomous_session_with_decision,
    _autonomous_session_with_gate,
    _legality_and_delivery_failed_registry,
    _resolution,
    _session_with_gate,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "hydramind"
_DIGEST = "sha256:" + "d" * 64
_HUMAN = DecisionActorKind.HUMAN
_ORCHESTRATOR = DecisionActorKind.ORCHESTRATOR

# ADR-0015 D2 and ADR-0016 (R5a), transcribed cell by cell; every other cell
# admits no decision.
_ADR_0015_D2: dict[tuple[GateRoute, DecisionActorKind], set[NodeResolution]] = {
    (GateRoute.UNVERIFIABLE, _HUMAN): {NodeResolution.REDO, NodeResolution.FAIL_SESSION},
    (GateRoute.DELIVERY_FAILED_AUTONOMOUS, _ORCHESTRATOR): {
        NodeResolution.REDO,
        NodeResolution.REPLACE,
        NodeResolution.ACCEPT,
        NodeResolution.FAIL_SESSION,
    },
    (GateRoute.DELIVERY_FAILED_DECLARED, _HUMAN): {
        NodeResolution.REDO,
        NodeResolution.ACCEPT,
        NodeResolution.FAIL_SESSION,
    },
    (GateRoute.EXECUTION_FAILED_AUTONOMOUS, _ORCHESTRATOR): {
        NodeResolution.REDO,
        NodeResolution.REPLACE,
        NodeResolution.FAIL_SESSION,
    },
}
_CELLS = [
    (route, actor, resolution)
    for route in GateRoute
    for actor in DecisionActorKind
    for resolution in NodeResolution
]


def test_table_has_forty_eight_cells() -> None:
    assert len(_CELLS) == 48


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "actor", "resolution"), _CELLS)
async def test_disposition_table_equals_adr_0015_d2(
    route: GateRoute,
    actor: DecisionActorKind,
    resolution: NodeResolution,
) -> None:
    _control, _session_id, gate = await _session_with_gate("missing report")
    allowed = resolution in _ADR_0015_D2.get((route, actor), set())
    accepted = ("failed_verifier",) if resolution is NodeResolution.ACCEPT else ()

    refusal = decision_refusal(
        gate.result,
        route,
        actor_kind=actor,
        resolution=resolution,
        accepted_checks=accepted,
    )

    assert (resolution in allowed_dispositions(route, actor)) is allowed
    assert (refusal is None) is allowed, refusal
    if not allowed:
        assert f"not {resolution.value}" in (refusal or "")


async def _stop(route: GateRoute) -> tuple[ControlPlane, str, Gate]:
    if route is GateRoute.UNVERIFIABLE:
        return await _autonomous_session_with_gate(status=CheckStatus.UNVERIFIABLE)
    if route is GateRoute.DELIVERY_FAILED_AUTONOMOUS:
        return await _autonomous_session_with_gate()
    return await _session_with_gate("missing report")


def _replace_revision(session: RuntimeSession) -> GoalWorkflowProposal:
    return GoalWorkflowProposal(
        goal=dict(session.goal or {}),
        blueprint=WorkflowBlueprint(
            name=session.workflow_blueprint.name,
            nodes=(WorkflowNodeSpec(key="next", role="writer"),),
        ),
    )


_STOP_CELLS = [
    (route, actor, resolution)
    for route in (
        GateRoute.UNVERIFIABLE,
        GateRoute.DELIVERY_FAILED_AUTONOMOUS,
        GateRoute.DELIVERY_FAILED_DECLARED,
    )
    for actor in DecisionActorKind
    for resolution in NodeResolution
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "actor", "resolution"), _STOP_CELLS)
async def test_submission_on_a_real_stop_follows_the_table(
    route: GateRoute,
    actor: DecisionActorKind,
    resolution: NodeResolution,
) -> None:
    # Negatives 1-3: a disallowed cell is refused with zero writes (an
    # orchestrator's refused round stays consumed); an allowed cell is applied
    # and recorded as exactly one fact with that actor.
    control, session_id, gate = await _stop(route)
    allowed = resolution in _ADR_0015_D2.get((route, actor), set())
    accepted = ("failed_verifier",) if resolution is NodeResolution.ACCEPT else ()
    stored = await control.service.get_session(session_id)
    if actor is _ORCHESTRATOR and stored.orchestration.value == "autonomous":
        await control.reserve_decision_round(session_id)
    before = await control.service.get_session(session_id)

    async def submit() -> None:
        if actor is _HUMAN:
            await control.submit_decision(
                session_id,
                HumanDecision(
                    gate_id=gate.id,
                    resolution=resolution,
                    accepted_checks=accepted,
                    actor="operator",
                ),
            )
            return
        revision = _replace_revision(before) if resolution is NodeResolution.REPLACE else None
        await control.consume_orchestrator_decision(
            session_id,
            _resolution(
                before.model_copy(
                    update={"decision_rounds_used": max(before.decision_rounds_used, 2)}
                ),
                gate,
                resolution,
                accepted_checks=accepted,
                revision=revision,
            ),
        )

    if not allowed:
        with pytest.raises(DecisionRefusedError):
            await submit()
        after = await control.service.get_session(session_id)
        assert after.model_dump(mode="json") == before.model_dump(mode="json")
        assert after.version == before.version
        assert all(fact.gate_id != gate.id for fact in after.decisions)
        return

    await submit()
    after = await control.service.get_session(session_id)
    [fact] = [item for item in after.decisions if item.gate_id == gate.id]
    assert (fact.actor_kind, fact.resolution, fact.route) == (actor, resolution, route)


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", list(NodeResolution))
async def test_failed_legality_admits_no_decision(resolution: NodeResolution) -> None:
    # Negative 4: R1 leaves no stop; any decision is refused and FAILED stays.
    control, session_id, decision = await _autonomous_session_with_decision(
        registry=_legality_and_delivery_failed_registry()
    )
    stored = await control.service.get_session(session_id)
    result = stored.nodes["work"].latest_attempt().committed_gate_result
    assert decision.kind.value == "fail" and result is not None

    with pytest.raises(DecisionRefusedError, match="unknown gate"):
        await control.submit_decision(
            session_id,
            HumanDecision(
                gate_id=result.id,
                resolution=resolution,
                accepted_checks=(
                    ("failed_verifier",) if resolution is NodeResolution.ACCEPT else ()
                ),
                actor="operator",
            ),
        )
    after = await control.service.get_session(session_id)
    assert after.status is SessionStatus.FAILED
    assert after.model_dump(mode="json") == stored.model_dump(mode="json")


@pytest.mark.asyncio
async def test_human_decision_does_not_take_the_next_orchestrator_round() -> None:
    # Negative 6: the next reserved round follows the last orchestrator round.
    control, session_id, gate = await _autonomous_session_with_gate(
        status=CheckStatus.UNVERIFIABLE
    )
    await control.submit_decision(
        session_id,
        HumanDecision(gate_id=gate.id, resolution=NodeResolution.REDO, actor="operator"),
    )
    reserved = await control.reserve_decision_round(session_id)
    assert reserved.decision_rounds_used == 2

    await control.consume_orchestrator_decision(
        session_id,
        OrchestratorDecision(
            round=2,
            trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
            expected_base_digest=reserved.workflow_digest,
            delta_digest=_DIGEST,
            reason="no change after the human redo",
        ),
    )

    stored = await control.service.get_session(session_id)
    assert [(fact.actor_kind, fact.round) for fact in stored.decisions] == [
        (_ORCHESTRATOR, 1),
        (_HUMAN, None),
        (_ORCHESTRATOR, 2),
    ]


@pytest.mark.asyncio
async def test_human_decision_does_not_move_the_returned_facts_window() -> None:
    # Negative 7: a node returned before the human fact stays in the window.
    control, session_id, gate = await _autonomous_session_with_gate(
        status=CheckStatus.UNVERIFIABLE
    )
    before = await control.service.get_session(session_id)
    assert [item.node_key for item in returned_node_facts(before)] == ["work"]

    await control.submit_decision(
        session_id,
        HumanDecision(gate_id=gate.id, resolution=NodeResolution.REDO, actor="operator"),
    )

    after = await control.service.get_session(session_id)
    assert after.decisions[-1].actor_kind is _HUMAN
    # Anchored at the human fact, "work" (returned no later) would drop out.
    assert after.nodes["work"].attempts[-1].finished_at <= after.decisions[-1].decided_at
    assert [item.node_key for item in returned_node_facts(after)] == ["work"]


def test_disposition_permission_lives_only_in_the_control_table() -> None:
    # Done 3: one table, one refusal function, one admission caller; the
    # orchestration layer never recomputes a permission.
    table_defs: list[str] = []
    refusal_callers: list[str] = []
    orchestration_refs: list[str] = []
    permission_names = {"ALLOWED_DISPOSITIONS", "allowed_dispositions", "decision_refusal"}
    for path in sorted(SRC.rglob("*.py")):
        relative = str(path.relative_to(SRC))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign | ast.Assign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(
                    isinstance(item, ast.Name) and item.id == "ALLOWED_DISPOSITIONS"
                    for item in targets
                ):
                    table_defs.append(relative)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "decision_refusal"
            ):
                refusal_callers.append(relative)
            if relative.startswith("orchestration/"):
                name = (
                    node.id
                    if isinstance(node, ast.Name)
                    else node.name
                    if isinstance(node, ast.alias)
                    else None
                )
                if name in permission_names:
                    orchestration_refs.append(f"{relative}:{name}")
    assert table_defs == ["control/gate_routes.py"]
    assert sorted(set(refusal_callers)) == ["control/session_decisions.py", "control/session_execution.py"]
    assert orchestration_refs == []
