"""S90 dead-surface freeze: projection + executor fail-closed (ADR-0007)."""

from __future__ import annotations

import pytest

from hydramind.control import (
    ControlPlane,
    InMemorySessionStore,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.mas import (
    AgentSpec,
    CollaborationProtocol,
    SharedWorkspace,
    TeamSpec,
    UnexecutedProtocolError,
)
from hydramind.orchestration.agent import OrchestratorAgent
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
)
from hydramind.orchestration.planning_contracts import (
    NodeExecutionMode,
    PlanTaskSpec,
)
from hydramind.testing import MockProvider


def _members() -> tuple[AgentSpec, ...]:
    return (
        AgentSpec(id="writer", role="writer"),
        AgentSpec(id="reviewer", role="reviewer"),
    )


def _executed_team() -> TeamSpec:
    return TeamSpec(
        id="team",
        members=_members(),
        protocol=CollaborationProtocol(coordinator_id="reviewer"),
        workspace=SharedWorkspace(id="shared"),
    )


def _team() -> TeamSpec:
    return TeamSpec(
        id="team",
        members=_members(),
        protocol=CollaborationProtocol(coordinator_id="reviewer"),
        workspace=SharedWorkspace(id="shared"),
    )


def test_projection_accepts_executed_team() -> None:
    node = PlanTaskSpec(
        key="collaborate",
        role="coordinator",
        team=_executed_team(),
        execution_mode=NodeExecutionMode.TEAM,
    ).to_workflow_node()
    assert node.config["execution_mode"] == "team"


def test_projection_rejects_unexecuted_team(monkeypatch: pytest.MonkeyPatch) -> None:
    # After S102 every declared collaboration capability is executed-or-removed, so
    # there is no naturally-unexecuted value. The freeze GUARD must still fail closed
    # for any FUTURE value added without a corresponding EXECUTED_* widening — proven
    # here by shrinking the executed-mode envelope so a normal TEAM becomes unexecuted.
    # The guard runs inside PlanTaskSpec's model validator (pydantic surfaces a ValueError).
    monkeypatch.setattr("hydramind.mas.capability.EXECUTED_MODES", frozenset())
    with pytest.raises(ValueError, match="not yet executed by the runtime") as exc:
        PlanTaskSpec(key="collaborate", role="coordinator", team=_team())
    assert "mode" in str(exc.value)


@pytest.mark.asyncio
async def test_executor_backstop_rejects_unexecuted_team(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Bypass PlanTaskSpec entirely (hand-authored mas_team config) to prove the
    # executor backstop fails closed before any member is spawned. Shrink the executed
    # envelope so the guard fires (see the projection test for rationale).
    monkeypatch.setattr("hydramind.mas.capability.EXECUTED_MODES", frozenset())

    agent = OrchestratorAgent(
        provider=MockProvider(),
        control=ControlPlane(SessionService(InMemorySessionStore())),
        workflow=WorkflowBlueprint(
            name="dead-surface-backstop",
            nodes=(WorkflowNodeSpec(key="collaborate", role="coordinator"),),
        ),
    )
    request = CollaborationExecutionRequest(
        session_id="sess",
        node_key="collaborate",
        execution_id="exec",
        trace_id="trace",
        messages=[],
        system="system",
        tools=[],
        agent_role="coordinator",
        node_config={"mas_team": _team().model_dump(mode="json")},
        harness_id=agent._execution_harness.name,
        child_harness=agent._execution_harness,
    )
    with pytest.raises(UnexecutedProtocolError):
        await agent._collaboration.invoke_team(request)
