"""WP2a: reaching an iteration's turn limit ends the loop and hands back a result.

There is no resource-exhaustion failure: the default tool loop records the calls
it did not execute. Whether that result meets the node's requirements is a
declared check's fact, routed by the fixed Control table.
"""

from __future__ import annotations

from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    ExecutionEpisodeOutcome,
    FailureCategory,
    InMemorySessionStore,
    NodeGatePolicy,
    ProposedTransitionKind,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionService,
    SessionStatus,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness import StopReason, ToolCall
from hydramind.orchestration import OrchestratorAgent
from hydramind.testing import MockProvider, ScriptedTurn
from hydramind.tools import ToolContext, ToolExecutionResult, ToolRegistry


def _echo_registry(executed: list[Any]) -> ToolRegistry:
    async def echo(args: Any, context: Any) -> ToolExecutionResult:
        del context
        executed.append(args["value"])
        return ToolExecutionResult.ok({"echo": args["value"]})

    tools = ToolRegistry(default_context=ToolContext(dry_run=False))
    tools.register_function(
        name="test.echo",
        description="echo",
        input_schema={"type": "object", "additionalProperties": True},
        handler=echo,
    )
    return tools


def _echo_call(call_id: str, value: int) -> ScriptedTurn:
    return ScriptedTurn(
        content="",
        tool_calls=(ToolCall(id=call_id, name="test.echo", arguments={"value": value}),),
        stop_reason=StopReason.TOOL_USE,
    )


def _no_gate_control(service: SessionService) -> ControlPlane:
    return ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )


def _single_node(policy: NodeGatePolicy = BUILTIN_NO_GATE_POLICY) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="turn-limit",
        nodes=(WorkflowNodeSpec(key="work", role="worker", gate_policy=policy),),
    )


def _admitted(session: RuntimeSession) -> ExecutionEpisodeOutcome:
    attempt = session.nodes["work"].latest_attempt()
    assert attempt is not None and attempt.admitted_outcome is not None
    return attempt.admitted_outcome


@pytest.mark.asyncio
async def test_tool_turn_limit_hands_back_the_report_with_unexecuted_calls() -> None:
    executed: list[Any] = []
    tools = _echo_registry(executed)
    service = SessionService(InMemorySessionStore())
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[_echo_call("c1", 1), _echo_call("c2", 2)]),
        control=_no_gate_control(service),
        workflow=_single_node(),
        tool_provider=tools,
        tool_runner=tools,
        max_tool_rounds=1,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)

    decision = await agent.run_session(session.id)

    assert decision.kind is RuntimeDecisionKind.COMPLETE
    stored = await service.get_session(session.id)
    assert stored.status is SessionStatus.COMPLETED
    outcome = _admitted(stored)
    assert outcome.failure is FailureCategory.NONE
    assert outcome.report.error is None
    assert outcome.proposed_transitions[0].kind is ProposedTransitionKind.COMPLETE
    # The first call ran and has evidence; the second never ran and has none.
    assert executed == [1]
    assert [(item.tool_call_id, item.round_no) for item in outcome.tool_evidence] == [("c1", 1)]
    assert len(stored.effect_requests) == 1
    assert outcome.report.output["unexecuted_tool_calls"] == [
        {"id": "c2", "name": "test.echo", "arguments": {"value": 2}}
    ]
