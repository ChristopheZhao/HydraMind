"""Orchestration binding from Agent results to node reports and Control proposals."""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ConfigDict

from hydramind.control.episode_contracts import (
    AgentReport,
    ExecutionEpisodeOutcome,
    FailureCategory,
    ProposedStateTransition,
    ProposedTransitionKind,
    RecoverySignal,
    RecoverySignalKind,
)
from hydramind.harness.base import InvocationResult, ToolCall
from hydramind.orchestration.execution_harness import (
    ChildExecutionRefusedError,
    ExecutionEpisodeResult,
)


class NodeEpisodeBinding(BaseModel):
    """Actual node occurrence coordinates used only by the node adapter."""
    model_config = ConfigDict(frozen=True)
    session_id: str
    node_key: str
    agent_role: str
    execution_id: str
    trace_id: str
    lease_token: str | None = None
    node_config: dict[str, Any] = {}


ReportBuilder = Callable[
    [str, str, InvocationResult],
    Awaitable[AgentReport] | AgentReport,
]
"""(node_key, agent_id, invocation_result) -> AgentReport."""


async def default_report_builder(
    node_key: str, agent_id: str, result: InvocationResult
) -> AgentReport:
    text = (result.content or "").strip()
    output: dict[str, Any] = {"text": text}
    if text.startswith("{") and text.endswith("}"):
        try:
            output = json.loads(text)
        except json.JSONDecodeError:
            pass
    return AgentReport(node_key=node_key, agent_id=agent_id, output=output)


def with_unexecuted_tool_calls(
    report: AgentReport, tool_calls: tuple[ToolCall, ...]
) -> AgentReport:
    """Record the calls a loop ended without executing; they have no results."""

    if not tool_calls:
        return report
    unexecuted = [
        {"id": call.id, "name": call.name, "arguments": call.arguments}
        for call in tool_calls
    ]
    return report.model_copy(
        update={"output": {**report.output, "unexecuted_tool_calls": unexecuted}}
    )



async def build_node_report(
    binding: NodeEpisodeBinding, result: ExecutionEpisodeResult,
    report_builder: ReportBuilder | None,
) -> AgentReport:
    invocation = result.invocation
    built = (report_builder or default_report_builder)(
        binding.node_key, binding.agent_role, invocation.model_copy(update={"tool_calls": ()})
    )
    report = built if isinstance(built, AgentReport) else await built
    return with_unexecuted_tool_calls(report, invocation.tool_calls).model_copy(update={
        "execution_id": binding.execution_id, "trace_id": binding.trace_id,
        "lease_token": binding.lease_token, "harness_id": result.harness_id,
    })


def node_execution_outcome(
    binding: NodeEpisodeBinding, report: AgentReport, result: ExecutionEpisodeResult,
) -> ExecutionEpisodeOutcome:
    failure = FailureCategory.NONE
    return ExecutionEpisodeOutcome(
        session_id=binding.session_id, node_key=binding.node_key,
        execution_id=binding.execution_id, trace_id=binding.trace_id,
        harness_id=result.harness_id, lease_token=binding.lease_token, report=report,
        failure=failure, final_result=_final_result(report),
        model_invocations=result.model_invocations, tool_evidence=result.tool_evidence,
        verifier_evidence=tuple(report.verifier_results), trace_event_refs=result.trace_event_refs,
        proposed_transitions=_proposed_transitions(report, failure),
        recovery_signals=_recovery_signals(failure),
    )


def child_refused_outcome(
    request: NodeEpisodeBinding,
    *,
    harness_id: str,
    lease_token: str | None,
    error: ChildExecutionRefusedError,
) -> ExecutionEpisodeOutcome:
    """End the episode on a recorded child refusal with a FAIL proposal.

    The refusal is an execution result, not a harness failure category: the
    outcome carries no ``FailureCategory`` and the gate authorizes the FAIL
    like any proposal, subject to the node's declared checks.
    """

    reason = str(error)
    report = AgentReport(
        node_key=request.node_key,
        agent_id=request.agent_role,
        harness_id=harness_id,
        execution_id=request.execution_id,
        trace_id=request.trace_id,
        lease_token=lease_token,
    )
    return ExecutionEpisodeOutcome(
        session_id=request.session_id,
        node_key=request.node_key,
        execution_id=request.execution_id,
        trace_id=request.trace_id,
        harness_id=harness_id,
        lease_token=lease_token,
        report=report,
        trace_event_refs=(f"{request.trace_id}:child-refused:{harness_id}",),
        proposed_transitions=(
            ProposedStateTransition(
                node_key=request.node_key,
                kind=ProposedTransitionKind.FAIL,
                reason=reason,
            ),
        ),
    )


def _final_result(report: AgentReport) -> str | None:
    """Best-effort typed final-result text from already-available report output."""

    text = report.output.get("text")
    return text if isinstance(text, str) else None


def _proposed_transitions(
    report: AgentReport, failure: FailureCategory
) -> tuple[ProposedStateTransition, ...]:
    """Propose (advisory) the transition implied by the completed report.

    Control AUTHORIZES + WRITES; this is emission-only derivation from existing
    data, so it adds no side effects and does not change behavior.
    """

    if failure is FailureCategory.NONE:
        kind = ProposedTransitionKind.COMPLETE
        reason = ""
    else:
        kind = ProposedTransitionKind.FAIL
        reason = failure.value
    return (
        ProposedStateTransition(node_key=report.node_key, kind=kind, reason=reason),
    )


def _recovery_signals(failure: FailureCategory) -> tuple[RecoverySignal, ...]:
    """Derive an advisory recovery signal from the typed failure classification."""

    if failure is FailureCategory.NONE:
        return ()
    return (
        RecoverySignal(
            kind=RecoverySignalKind.NON_RETRYABLE,
            failure=failure,
            detail=failure.value,
        ),
    )
