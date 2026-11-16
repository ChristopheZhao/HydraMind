"""Node context and report binding around the general Agent Harness."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from hydramind.control.episode_checks import committed_child_legality_checks
from hydramind.control.episode_contracts import (
    AgentExecutionTrace,
    ExecutionEpisodeOutcome,
    ExecutionEpisodeResult,
)
from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.models import RuntimeSession
from hydramind.control.session_execution import (
    validate_execution_request,
    validated_execution_receipt,
)
from hydramind.harness.base import Message, MessageRole, ToolSpec
from hydramind.mas import AgentSpec
from hydramind.orchestration.agent_context import AgentPromptContextBuilder
from hydramind.orchestration.agent_execution import AgentExecutionRuntime, _with_speaker_name
from hydramind.orchestration.agent_tools import AgentToolExecutor
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
    CollaborationExecutor,
)
from hydramind.orchestration.collaboration_member import tools_for_agent
from hydramind.orchestration.execution_harness import (
    ChildExecutionRefusedError,
    ExecutionEpisodeRequest,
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
    def tools_for(self, node_key: str) -> list[ToolSpec]: ...


NodeInvocationHandler = Callable[..., Awaitable[ExecutionEpisodeResult]]


class _NoToolProvider:
    def tools_for(self, node_key: str) -> list[ToolSpec]:
        return []


def execution_request_payload(request: ExecutionEpisodeRequest) -> dict[str, Any]:
    """The semantic request Control binds, without live capabilities or coordinates."""
    return request.model_dump(mode="json", exclude={"trace", "execute_tools"})


class AgentNodeInvoker:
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

    async def prepare_request(
        self, *, session: RuntimeSession, node_key: str, trace_id: str,
    ) -> ExecutionEpisodeRequest:
        spec = session.workflow_blueprint.node_spec(node_key)
        system, user = await self._context_builder.compose_messages(session, node_key, spec.role)
        configured = spec.config.get("mas_agent")
        actor = AgentSpec.model_validate(configured) if configured is not None else None
        if actor is not None:
            if actor.role != spec.role:
                raise RuntimeError("configured Agent role differs from the admitted node role")
            if actor.instructions:
                system = actor.instructions
        available_tools = self._tools.tools_for(node_key)
        tools = tuple(tools_for_agent(available_tools or None, actor) or ()) if actor is not None else tuple(available_tools)
        messages: tuple[Message, ...] = (Message(role=MessageRole.USER, content=user),)
        if resolve_node_execution_mode(spec.config) is NodeExecutionMode.SUBAGENT:
            messages = tuple(_with_speaker_name(message, spec.role) for message in messages)
        return ExecutionEpisodeRequest(
            agent=(actor or AgentSpec(id=spec.role, role=spec.role)).model_copy(update={
                "instructions": system, "tools": tuple(tool.name for tool in tools),
            }),
            messages=messages, model_role=spec.role, model_hint=self._execution.model_hint,
            tools=tools,
            trace=AgentExecutionTrace(session_id=session.id, node_key=node_key, trace_id=trace_id,
                                      assignment_id=session.nodes[node_key].assignment_id),
        )

    async def invoke(
        self, *, session: RuntimeSession, node_key: str, agent_role: str,
        node_config: dict[str, Any], execution_id: str, trace_id: str,
        harness: ExecutionHarness, lease_token: str | None = None,
        prepared_request: ExecutionEpisodeRequest | None = None,
    ) -> ExecutionEpisodeOutcome:
        authority = await self._execution.control.service.get_session(session.id)
        require_node_execution_authority(authority, node_key)
        spec = authority.workflow_blueprint.node_spec(node_key)
        if node_config != spec.config or agent_role != spec.role:
            raise RuntimeError("node execution configuration differs from the admitted workflow")
        node = authority.nodes[node_key]
        attempt = next((item for item in node.attempts if item.id == execution_id), None)
        if attempt is None or attempt.assignment_id is None or attempt.assignment_id != node.assignment_id:
            raise RuntimeError("node execution assignment binding is missing or stale")
        if attempt.harness_id != harness.name or attempt.trace_id != trace_id:
            raise RuntimeError("selected Harness or trace conflicts with actual execution")
        request = prepared_request or await self.prepare_request(
            session=session, node_key=node_key, trace_id=trace_id,
        )
        request = request.model_copy(update={
            "trace": AgentExecutionTrace(session_id=session.id, node_key=node_key,
                                         execution_id=execution_id, trace_id=trace_id,
                                         assignment_id=attempt.assignment_id),
            "execute_tools": self._tool_executor.bind(
                session_id=session.id, node_key=node_key, execution_id=execution_id,
                trace_id=trace_id, tools=request.tools, agent_role=agent_role,
                lease_token=lease_token,
            ),
        })
        mode = resolve_node_execution_mode(node_config)
        binding = NodeEpisodeBinding(
            session_id=session.id, node_key=node_key, agent_role=agent_role,
            execution_id=execution_id, trace_id=trace_id, lease_token=lease_token,
            node_config=node_config,
        )
        receipt_digest = None
        if mode is NodeExecutionMode.SUBAGENT:
            if lease_token is None:
                raise RuntimeError("actual SUBAGENT execution requires an active claim")
            validate_execution_request(authority, attempt, execution_request_payload(request))
            await self._execution.control.service.assert_execution_lease(
                session.id, execution_id, lease_token=lease_token,
            )
            if attempt.episode_receipt is None:
                result = await self._dispatch_subagent(request, harness=harness, lease_token=lease_token)
                captured = await self._execution.control.record_execution_receipt(
                    session.id, execution_id, request_payload=execution_request_payload(request),
                    trace=request.trace, result=result, lease_token=lease_token,
                )
                receipt = captured.episode_receipt
                receipt_digest = captured.episode_receipt_digest
            else:
                receipt = validated_execution_receipt(authority, attempt, require_current=True)
                receipt_digest = attempt.episode_receipt_digest
            if receipt is None or receipt_digest is None:
                raise RuntimeError("Control omitted the actual Agent execution receipt")
            result = receipt.result
        elif mode is NodeExecutionMode.DIRECT:
            result = await self._dispatch_direct(request, harness=harness)
        else:
            collaboration_request = CollaborationExecutionRequest(
                session_id=session.id, node_key=node_key, execution_id=execution_id,
                assignment_id=attempt.assignment_id, trace_id=trace_id,
                messages=list(request.messages), system=request.agent.instructions,
                tools=list(request.tools) or None, agent_role=agent_role,
                node_config=node_config, harness_id=harness.name, child_harness=harness,
            )
            if committed_child_legality_checks(authority, node_key, execution_id):
                return child_refused_outcome(binding, harness_id=harness.name,
                    lease_token=lease_token, reason="Control retained a child legality refusal")
            try:
                result = await self._dispatch_team(collaboration_request)
            except ChildExecutionRefusedError as exc:
                return child_refused_outcome(binding, harness_id=harness.name,
                                             lease_token=lease_token, reason=str(exc))
        report = await build_node_report(binding, result, self._report_builder)
        if self._verifier_runner is not None:
            report = await self._verifier_runner.verify(
                session=session, node_config=node_config, report=report,
            )
        return node_execution_outcome(binding, report, result,
                                      source_receipt_digest=receipt_digest)

    async def _dispatch_direct(
        self, request: ExecutionEpisodeRequest, *, harness: ExecutionHarness,
    ) -> ExecutionEpisodeResult:
        return await harness.run_episode(request)

    async def _dispatch_subagent(
        self, request: ExecutionEpisodeRequest, *, harness: ExecutionHarness, lease_token: str,
    ) -> ExecutionEpisodeResult:
        return await self._execution.invoke_subagent(
            request=request, harness=harness, lease_token=lease_token,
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
