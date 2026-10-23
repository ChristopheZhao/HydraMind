"""Single-node invocation runtime for OrchestratorAgent."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from hydramind.control.episode_contracts import (
    AgentReport,
    ModelInvocationEvidence,
    ToolCallEvidence,
)
from hydramind.control.models import RuntimeSession
from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    ToolCall,
    ToolSpec,
)
from hydramind.orchestration.agent_context import AgentPromptContextBuilder
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.agent_tools import AgentToolLoop
from hydramind.orchestration.agent_tools import (
    subagent_tool_origin as _subagent_tool_origin,
)
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
    CollaborationExecutor,
)
from hydramind.orchestration.collaboration_contracts import (
    CollaborationInvocationResult,
)
from hydramind.orchestration.planning_contracts import (
    NodeExecutionMode,
    resolve_node_execution_mode,
)
from hydramind.orchestration.verification import VerifierRunner

if TYPE_CHECKING:
    from hydramind.orchestration.execution_harness import (
        ExecutionHarness,
        SubagentSpawnRequest,
    )


@runtime_checkable
class ToolProvider(Protocol):
    """Returns the tools available to a given node."""

    def tools_for(self, node_key: str) -> list[ToolSpec]: ...


ReportBuilder = Callable[
    [str, str, InvocationResult],
    Awaitable[AgentReport] | AgentReport,
]
"""(node_key, agent_id, invocation_result) -> AgentReport."""


NodeDispatchResult = InvocationResult | CollaborationInvocationResult
NodeInvocationHandler = Callable[..., Awaitable[NodeDispatchResult]]
"""A node dispatch handler keyed on :class:`NodeExecutionMode`."""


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


class _NoToolProvider:
    def tools_for(self, node_key: str) -> list[ToolSpec]:
        return []


@dataclass(frozen=True)
class AgentNodeInvocationResult:
    """Typed report plus evidence collected without parsing report output."""

    report: AgentReport
    model_invocations: tuple[ModelInvocationEvidence, ...]
    tool_evidence: tuple[ToolCallEvidence, ...]


class AgentNodeInvoker:
    """Owns prompt, dispatch, tool-loop, report, and verifier wiring for one node."""

    def __init__(
        self,
        *,
        execution: AgentExecutionRuntime,
        context_builder: AgentPromptContextBuilder,
        tool_provider: ToolProvider | None,
        tool_loop: AgentToolLoop,
        collaboration: CollaborationExecutor,
        report_builder: ReportBuilder | None,
        verifier_runner: VerifierRunner | None,
    ) -> None:
        self._execution = execution
        self._context_builder = context_builder
        self._tools = tool_provider or _NoToolProvider()
        self._tool_loop = tool_loop
        self._collaboration = collaboration
        self._report_builder = report_builder or default_report_builder
        self._verifier_runner = verifier_runner

    def dispatch_table(
        self,
    ) -> dict[NodeExecutionMode, NodeInvocationHandler]:
        """Return typed node dispatch handlers for every execution mode."""

        return {
            NodeExecutionMode.DIRECT: self._dispatch_direct,
            NodeExecutionMode.SUBAGENT: self._dispatch_subagent,
            NodeExecutionMode.TEAM: self._dispatch_team,
        }

    async def invoke(
        self,
        *,
        session: RuntimeSession,
        node_key: str,
        agent_role: str,
        node_config: dict[str, Any],
        execution_id: str,
        trace_id: str,
        harness_id: str,
        child_harness: ExecutionHarness | None = None,
        lease_token: str | None = None,
    ) -> AgentNodeInvocationResult:
        system, user = await self._context_builder.compose_messages(
            session,
            node_key,
            agent_role,
        )
        tools = self._tools.tools_for(node_key) or None
        messages = [Message(role=MessageRole.USER, content=user)]
        mode = resolve_node_execution_mode(node_config)
        collaboration_request = CollaborationExecutionRequest(
            session_id=session.id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            messages=messages,
            system=system,
            tools=tools,
            agent_role=agent_role,
            node_config=node_config,
            harness_id=harness_id,
            child_harness=child_harness,
        )
        handler = self.dispatch_table()[mode]
        dispatched = await handler(
            session_id=session.id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            messages=messages,
            system=system,
            tools=tools,
            role=agent_role,
            harness_id=harness_id,
            collaboration_request=collaboration_request,
        )
        if isinstance(dispatched, CollaborationInvocationResult):
            invocation = dispatched.invocation
            model_invocations = dispatched.model_invocations
            tool_evidence = dispatched.tool_evidence
        else:
            invocation = dispatched
            model_invocations = (
                _model_invocation_evidence(invocation, round_no=0, trace_id=trace_id),
            )
            tool_evidence = ()
        if tools and mode is not NodeExecutionMode.TEAM:
            tool_origin = (
                _subagent_tool_origin(invocation, agent_role)
                if mode is NodeExecutionMode.SUBAGENT
                else None
            )
            drained = await self._tool_loop.drain_tool_calls(
                session_id=session.id,
                node_key=node_key,
                execution_id=execution_id,
                trace_id=trace_id,
                invocation=invocation,
                messages=messages,
                system=system,
                tools=tools,
                agent_role=agent_role,
                tool_origin=tool_origin,
            )
            invocation = drained.invocation
            model_invocations = drained.model_invocations
            tool_evidence = drained.tool_evidence
        # Reaching the turn limit ends this loop: the report carries what the
        # agent produced and states any remaining calls as unexecuted.
        pending = invocation.tool_calls
        built = self._report_builder(
            node_key, agent_role, invocation.model_copy(update={"tool_calls": ()})
        )
        report = built if isinstance(built, AgentReport) else await built
        report = with_unexecuted_tool_calls(report, pending).model_copy(
            update={
                "execution_id": execution_id,
                "trace_id": trace_id,
                "lease_token": lease_token,
            }
        )
        if self._verifier_runner is not None:
            report = await self._verifier_runner.verify(
                session=session,
                node_config=node_config,
                report=report,
            )
        return AgentNodeInvocationResult(
            report=report,
            model_invocations=model_invocations,
            tool_evidence=tool_evidence,
        )

    async def invoke_delegation(
        self,
        *,
        session: RuntimeSession,
        node_key: str,
        node_config: dict[str, Any],
        execution_id: str,
        trace_id: str,
        harness_id: str,
        lease_token: str | None,
        delegation: SubagentSpawnRequest,
    ) -> AgentNodeInvocationResult:
        """Run an admitted child delegation as a direct episode in this Harness."""

        tools = list(delegation.tools) or None
        messages = list(
            delegation.parent_context.seed_messages
            if delegation.parent_context is not None
            else ()
        )
        invocation = await self._execution.invoke_model(
            session_id=session.id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            messages=messages,
            system=delegation.instructions,
            tools=tools,
            role=delegation.role,
            round_no=0,
        )
        model_invocations: tuple[ModelInvocationEvidence, ...] = (
            _model_invocation_evidence(invocation, round_no=0, trace_id=trace_id),
        )
        tool_evidence: tuple[ToolCallEvidence, ...] = ()
        if tools:
            drained = await self._tool_loop.drain_tool_calls(
                session_id=session.id,
                node_key=node_key,
                execution_id=execution_id,
                trace_id=trace_id,
                invocation=invocation,
                messages=messages,
                system=delegation.instructions,
                tools=tools,
                agent_role=delegation.role,
            )
            invocation = drained.invocation
            model_invocations = drained.model_invocations
            tool_evidence = drained.tool_evidence
        pending = invocation.tool_calls
        built = self._report_builder(
            node_key, delegation.role, invocation.model_copy(update={"tool_calls": ()})
        )
        report = built if isinstance(built, AgentReport) else await built
        report = with_unexecuted_tool_calls(report, pending).model_copy(
            update={
                "execution_id": execution_id,
                "trace_id": trace_id,
                "harness_id": harness_id,
                "lease_token": lease_token,
            }
        )
        # A team member may be only one partial contribution. Task-level
        # verification stays on the outer node episode; the child GateResult
        # still proves execution integrity and any persisted child gate policy.
        return AgentNodeInvocationResult(
            report=report,
            model_invocations=model_invocations,
            tool_evidence=tool_evidence,
        )

    async def _dispatch_direct(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        messages: list[Message],
        system: str,
        tools: list[ToolSpec] | None,
        role: str,
        harness_id: str,
        collaboration_request: CollaborationExecutionRequest,
    ) -> InvocationResult:
        del collaboration_request, harness_id
        return await self._execution.invoke_model(
            session_id=session_id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            messages=messages,
            system=system,
            tools=tools,
            role=role,
            round_no=0,
        )

    async def _dispatch_subagent(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        messages: list[Message],
        system: str,
        tools: list[ToolSpec] | None,
        role: str,
        harness_id: str,
        collaboration_request: CollaborationExecutionRequest,
    ) -> InvocationResult:
        child_harness = collaboration_request.child_harness
        if child_harness is None:
            raise RuntimeError("subagent execution requires the selected Harness")
        return await self._execution.invoke_subagent(
            session_id=session_id,
            node_key=node_key,
            execution_id=execution_id,
            trace_id=trace_id,
            messages=messages,
            system=system,
            tools=tools,
            role=role,
            harness_id=harness_id,
            node_config=collaboration_request.node_config,
            child_harness=child_harness,
        )

    async def _dispatch_team(
        self,
        *,
        session_id: str,
        node_key: str,
        execution_id: str,
        trace_id: str,
        messages: list[Message],
        system: str,
        tools: list[ToolSpec] | None,
        role: str,
        harness_id: str,
        collaboration_request: CollaborationExecutionRequest,
    ) -> CollaborationInvocationResult:
        if collaboration_request.child_harness is None:
            raise RuntimeError("team execution requires the selected Harness")
        del (
            session_id,
            node_key,
            execution_id,
            trace_id,
            messages,
            system,
            tools,
            role,
            harness_id,
        )
        return await self._collaboration.invoke_team(collaboration_request)


def _model_invocation_evidence(
    invocation: InvocationResult,
    *,
    round_no: int,
    trace_id: str,
) -> ModelInvocationEvidence:
    return ModelInvocationEvidence(
        model_id=invocation.model_id,
        round_no=round_no,
        input_tokens=invocation.usage.input_tokens,
        output_tokens=invocation.usage.output_tokens,
        stop_reason=invocation.stop_reason.value,
        trace_id=trace_id,
    )


__all__ = [
    "AgentNodeInvocationResult",
    "AgentNodeInvoker",
    "NodeInvocationHandler",
    "ReportBuilder",
    "ToolProvider",
    "default_report_builder",
    "with_unexecuted_tool_calls",
]
