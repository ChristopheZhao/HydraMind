"""G2 O7: the session result is named by the completing decision (ADR-0014 D1).

Autonomous: the orchestrator's complete names ``result_nodes``; declared: the
result is the admitted DAG's sinks. Control derives ``summary_output`` from the
named nodes' committed outputs; no code picks "the last completed node".
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    InMemorySessionStore,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    SessionTransitionKind,
    SessionTransitionProposal,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration import (
    ExecutionPlan,
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    OrchestratorAgent,
    PlanDelta,
    PlanTaskSpec,
)
from hydramind.orchestration.goal_repair import DecisionRequest
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import goal_session_service, verifier_gate_fn


class _CompletingPlanner:
    """Plans research -> write and completes naming ``result_nodes``."""

    def __init__(self, result_nodes: tuple[str, ...]) -> None:
        self.result_nodes = result_nodes

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        return ExecutionPlan(
            name="two-node-chain",
            goal=goal,
            tasks=(
                PlanTaskSpec(key="research", role="researcher"),
                PlanTaskSpec(key="write", role="writer", requires=("research",)),
            ),
        )

    async def revise_plan(
        self, *_args: object, decision: DecisionRequest | None = None, **_kwargs: object
    ) -> PlanDelta:
        return PlanDelta(rationale="done", complete=True, result_nodes=self.result_nodes)


def _goal_agent(
    service: SessionService, planner: _CompletingPlanner, observer: ListObserver, rounds: int
) -> GoalDrivenOrchestratorAgent:
    return GoalDrivenOrchestratorAgent(
        provider=MockProvider(
            scripted=[
                ScriptedTurn(content='{"research": "notes"}'),
                ScriptedTurn(content='{"report": "final"}'),
            ]
        ),
        control=ControlPlane(service, gate_fn=verifier_gate_fn()),
        planner=planner,
        emitter=Emitter([observer]),
        max_decision_rounds=rounds,
        decision_rounds_threshold=0,
    )


@pytest.mark.asyncio
async def test_autonomous_result_is_the_node_the_complete_decision_names() -> None:
    # Done 8: "write" completes last, but the orchestrator names "research".
    service = goal_session_service()
    agent = _goal_agent(service, _CompletingPlanner(("research",)), ListObserver(), 4)

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    assert session.status is SessionStatus.COMPLETED
    last = max(session.nodes.values(), key=lambda node: node.updated_at)
    assert last.key == "write"
    assert session.summary_output == {
        "research": session.nodes["research"].latest_attempt().output
    }
    assert session.committed_session_transition is not None
    assert session.committed_session_transition.proposal.result_nodes == ("research",)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result_nodes",
    [(), ("ghost",), ("write", "write")],
    ids=["missing", "not-in-workflow", "duplicate"],
)
async def test_complete_with_missing_or_invalid_result_nodes_is_a_refused_round(
    result_nodes: tuple[str, ...],
) -> None:
    # Negative 12: zero-write refusal, each refusal consumes its round.
    observer = ListObserver()
    service = goal_session_service()
    agent = _goal_agent(service, _CompletingPlanner(result_nodes), observer, 3)

    session = await agent.run_goal(GoalSpec(objective="Research then write"))

    refused = [
        event
        for event in observer.events
        if event.kind is ObservationEventKind.ORCHESTRATOR_PLANNING_FAILED
    ]
    assert [event.detail["round"] for event in refused] == [2, 3]
    assert all(event.detail["error_type"] == "DecisionRefusedError" for event in refused)
    assert session.status is SessionStatus.FAILED
    assert session.committed_session_transition is None
    assert session.summary_output == {}
    assert [fact.round for fact in session.decisions] == [1]


def test_proposal_cannot_carry_a_caller_summary() -> None:
    # Negative 13: the caller names result nodes; it cannot supply content.
    with pytest.raises(ValidationError, match="summary"):
        SessionTransitionProposal(
            session_id="sess-1",
            kind=SessionTransitionKind.COMPLETE,
            workflow_version="1",
            workflow_digest="a" * 64,
            committed_nodes=(),
            result_nodes=("work",),
            summary={"forged": True},  # type: ignore[call-arg]
        )
    assert "summary" not in SessionTransitionProposal.model_fields


def _declared(order: tuple[str, ...]) -> WorkflowBlueprint:
    specs = {
        "source": WorkflowNodeSpec(
            key="source", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY
        ),
        "late": WorkflowNodeSpec(
            key="late", role="writer", requires=("source",), gate_policy=BUILTIN_NO_GATE_POLICY
        ),
        "early": WorkflowNodeSpec(key="early", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY),
    }
    return WorkflowBlueprint(name="declared-sinks", nodes=tuple(specs[key] for key in order))


async def _run_declared(order: tuple[str, ...]) -> tuple[list[str], dict[str, object]]:
    service = SessionService(InMemorySessionStore())
    outputs = {"source": '{"v": "s"}', "late": '{"v": "l"}', "early": '{"v": "e"}'}
    blueprint = _declared(order)
    # Ready nodes run in blueprint order, so the two orders complete differently.
    ready_order = {
        ("source", "late", "early"): ("source", "late", "early"),
        ("early", "source", "late"): ("early", "source", "late"),
    }[order]
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content=outputs[key]) for key in ready_order]),
        control=ControlPlane(service, gate_fn=verifier_gate_fn()),
        workflow=blueprint,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.COMPLETED
    completion = [
        node.key for node in sorted(stored.nodes.values(), key=lambda node: node.updated_at)
    ]
    return completion, stored.summary_output


def test_declared_result_nodes_are_the_dag_sinks_in_blueprint_order() -> None:
    blueprint = _declared(("source", "late", "early"))
    assert OrchestratorAgent.declared_result_nodes(blueprint) == ("late", "early")


@pytest.mark.asyncio
async def test_declared_result_does_not_depend_on_completion_order() -> None:
    first_order, first = await _run_declared(("source", "late", "early"))
    second_order, second = await _run_declared(("early", "source", "late"))

    assert first_order[-1] != second_order[-1]
    assert first == second == {"late": {"v": "l"}, "early": {"v": "e"}}
