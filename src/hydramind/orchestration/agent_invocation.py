"""Node-side context, collaboration, report and verifier binding."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from hydramind.control.episode_checks import committed_child_legality_checks
from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.models import RuntimeSession
from hydramind.harness.base import Message, MessageRole, ToolSpec
from hydramind.mas import AgentSpec
from hydramind.orchestration.agent_context import AgentPromptContextBuilder
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.agent_tools import AgentToolExecutor
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
    CollaborationExecutor,
)
from hydramind.orchestration.execution_harness import (
    AgentExecutionTrace,
    ChildExecutionRefusedError,
    ExecutionEpisodeRequest,
    ExecutionEpisodeResult,
    ExecutionHarness,
)
from hydramind.orchestration.node_episode import (
    NodeEpisodeBinding,
    ReportBuilder,
    build_node_report,
    child_refused_outcome,
    default_report_builder,
    node_execution_outcome,
)
from hydramind.orchestration.planning_contracts import (
    NodeExecutionMode,
    resolve_node_execution_mode,
)
from hydramind.orchestration.verification import VerifierRunner


@runtime_checkable
class ToolProvider(Protocol):
    """Returns the tools available to a given node."""

    def tools_for(self, node_key: str) -> list[ToolSpec]: ...



NodeInvocationHandler = Callable[..., Awaitable[ExecutionEpisodeResult]]


class _NoToolProvider:
    def tools_for(self, node_key: str) -> list[ToolSpec]:
        return []


class AgentNodeInvoker:
    """Compose node behavior around the selected general Agent Harness."""

    def __init__(
        self, *, execution: AgentExecutionRuntime, context_builder: AgentPromptContextBuilder,
        tool_provider: ToolProvider | None, tool_executor: AgentToolExecutor,
        collaboration: CollaborationExecutor, report_builder: ReportBuilder | None,
        verifier_runner: VerifierRunner | None,
    ) -> None:
        self._execution = execution
        self._context_builder = context_builder
        self._tools = tool_provider or _NoToolProvider()
        self._tool_executor = tool_executor
        self._collaboration = collaboration
        self._report_builder = report_builder
        self._verifier_runner = verifier_runner

    def dispatch_table(self) -> dict[NodeExecutionMode, NodeInvocationHandler]:
        return {
            NodeExecutionMode.DIRECT: self._dispatch_direct,
            NodeExecutionMode.SUBAGENT: self._dispatch_subagent,
            NodeExecutionMode.TEAM: self._dispatch_team,
        }

    async def invoke(
        self, *, session: RuntimeSession, node_key: str, agent_role: str,
        node_config: dict[str, Any], execution_id: str, trace_id: str,
        harness: ExecutionHarness, lease_token: str | None = None,
    ) -> ExecutionEpisodeOutcome:
        authority = await self._execution.control.service.get_session(session.id)
        require_node_execution_authority(authority, node_key)
        if node_config != authority.workflow_blueprint.node_spec(node_key).config:
            raise RuntimeError("node execution configuration differs from the admitted workflow")
        node = authority.nodes[node_key]
        parent = next((item for item in node.attempts if item.id == execution_id), None)
        if (
            parent is None or parent.assignment_id is None
            or parent.assignment_id != node.assignment_id
        ):
            raise RuntimeError("node execution assignment binding is missing or stale")
        system, user = await self._context_builder.compose_messages(session, node_key, agent_role)
        request = CollaborationExecutionRequest(
            session_id=session.id, node_key=node_key, execution_id=execution_id,
            assignment_id=parent.assignment_id,
            trace_id=trace_id, messages=[Message(role=MessageRole.USER, content=user)],
            system=system, tools=self._tools.tools_for(node_key) or None,
            agent_role=agent_role, node_config=node_config, harness_id=harness.name,
            child_harness=harness,
        )
        binding = NodeEpisodeBinding(
            session_id=session.id, node_key=node_key, agent_role=agent_role,
            execution_id=execution_id, trace_id=trace_id, lease_token=lease_token,
            node_config=node_config,
        )
        if committed_child_legality_checks(authority, node_key, execution_id):
            return child_refused_outcome(
                binding, harness_id=harness.name, lease_token=lease_token,
                reason="Control retained a child legality refusal",
            )
        try:
            result = await self.dispatch_table()[resolve_node_execution_mode(node_config)](request)
        except ChildExecutionRefusedError as exc:
            return child_refused_outcome(binding, harness_id=harness.name,
                                         lease_token=lease_token, reason=str(exc))
        report = await build_node_report(binding, result, self._report_builder)
        if self._verifier_runner is not None:
            report = await self._verifier_runner.verify(
                session=session, node_config=node_config, report=report,
            )
        return node_execution_outcome(binding, report, result)

    async def _dispatch_direct(self, request: CollaborationExecutionRequest) -> ExecutionEpisodeResult:
        harness = request.child_harness
        if harness is None:
            raise RuntimeError("direct Agent execution requires the selected Harness")
        tools = tuple(request.tools or ())
        return await harness.run_episode(ExecutionEpisodeRequest(
            agent=AgentSpec(id=request.agent_role, role=request.agent_role, instructions=request.system,
                            tools=tuple(tool.name for tool in tools)),
            messages=tuple(request.messages), model_role=request.agent_role,
            model_hint=self._execution.model_hint, tools=tools,
            trace=AgentExecutionTrace(
                session_id=request.session_id, node_key=request.node_key,
                execution_id=request.execution_id, trace_id=request.trace_id,
            ),
            execute_tools=self._tool_executor.bind(
                session_id=request.session_id, node_key=request.node_key,
                execution_id=request.execution_id, trace_id=request.trace_id,
                tools=tools, agent_role=request.agent_role,
            ),
        ))

    async def _dispatch_subagent(self, request: CollaborationExecutionRequest) -> ExecutionEpisodeResult:
        if request.child_harness is None:
            raise RuntimeError("subagent execution requires the selected Harness")
        return await self._execution.invoke_subagent(
            session_id=request.session_id, node_key=request.node_key,
            execution_id=request.execution_id, trace_id=request.trace_id,
            assignment_id=request.assignment_id,
            messages=request.messages, system=request.system, tools=request.tools,
            role=request.agent_role, harness_id=request.harness_id,
            node_config=request.node_config, child_harness=request.child_harness,
        )

    async def _dispatch_team(self, request: CollaborationExecutionRequest) -> ExecutionEpisodeResult:
        if request.child_harness is None:
            raise RuntimeError("team execution requires the selected Harness")
        result = await self._collaboration.invoke_team(request)
        return ExecutionEpisodeResult(
            invocation=result.invocation, harness_id=request.harness_id,
            model_invocations=result.model_invocations, tool_evidence=result.tool_evidence,
            trace_event_refs=(f"{request.trace_id}:episode:{request.harness_id}",),
        )


__all__ = ["AgentNodeInvoker", "NodeInvocationHandler", "ReportBuilder", "ToolProvider", "default_report_builder"]
