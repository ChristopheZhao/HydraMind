"""Native team member runtime helpers for collaboration execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hydramind.control.session_durable_interactions import child_result_content
from hydramind.harness.base import (
    InvocationResult,
    Message,
    ToolSpec,
)
from hydramind.mas import ORCHESTRATOR_ACTOR_ID, AgentSpec, TeamSpec
from hydramind.orchestration.agent_execution import (
    AgentExecutionRuntime,
    invocation_from_child_outcome,
)
from hydramind.orchestration.collaboration_contracts import (
    CollaborationExecutionRequest,
)
from hydramind.orchestration.coordination_projection import DecisionProjection
from hydramind.orchestration.execution_harness import (
    SubagentContext,
    SubagentSpawnRequest,
)


class NativeTeamMemberRunner:
    """Run one team actor's turn (a roster sub-agent, or the orchestrator, ADR-0013).

    Orchestration owns spawn timing; the selected child Harness owns episode
    execution and Control owns durable occurrence and commit facts.
    """

    def __init__(
        self,
        *,
        execution: AgentExecutionRuntime,
    ) -> None:
        self._execution = execution

    async def run(
        self,
        *,
        member: AgentSpec,
        team: TeamSpec,
        request: CollaborationExecutionRequest,
        interaction_id: str,
        turn_index: int,
        available_tools: list[ToolSpec] | None,
        seed_messages: tuple[Message, ...] = (),
        decision_projection: DecisionProjection | None = None,
    ) -> NativeTeamMemberResult:
        if request.child_harness is None:
            raise RuntimeError("team member execution requires the selected Harness")
        tools = tools_for_agent(available_tools, member)
        instructions = member.instructions or request.system
        spawn_request = SubagentSpawnRequest(
            role=member.role,
            instructions=instructions,
            tools=tuple(tools or ()),
            parent_context=SubagentContext(
                seed_messages=member_seed_messages(
                    team=team, member=member, request=request, seed_messages=seed_messages
                ),
                metadata=member_parent_metadata(
                    team=team,
                    member=member,
                    request=request,
                ),
            ),
        )
        child_trace_id = f"{request.trace_id}:child:{turn_index}:{member.id}"
        outcome = await self._execution.invoke_child_episode(
            session_id=request.session_id,
            node_key=request.node_key,
            parent_execution_id=request.execution_id,
            node_config=request.node_config,
            interaction_id=interaction_id,
            interaction_kind="team",
            turn_index=turn_index,
            actor_id=member.id,
            spawn_request=spawn_request,
            child_trace_id=child_trace_id,
            child_harness=request.child_harness,
            team_id=team.id,
            protocol_mode=team.protocol.mode.value,
            topology=team.protocol.topology.value,
            member_ids=tuple(item.id for item in team.members),
            workspace_id=team.workspace.id if team.workspace else None,
            decision_projection=decision_projection,
        )
        result = invocation_from_child_outcome(
            outcome,
            provider_id=self._execution.provider.name,
            subagent_id=outcome.execution_id,
        )
        return NativeTeamMemberResult(
            payload=member_result_payload(
                member=member,
                subagent_id=outcome.execution_id,
                result=result,
                content=child_result_content(outcome),
                drained_tool_calls=len(outcome.tool_evidence),
                execution_harness=outcome.harness_id,
            ),
        )


@dataclass(frozen=True)
class NativeTeamMemberResult:
    payload: dict[str, Any]


def member_seed_messages(
    *,
    team: TeamSpec,
    member: AgentSpec,
    request: CollaborationExecutionRequest,
    seed_messages: tuple[Message, ...],
) -> tuple[Message, ...]:
    """What one actor's episode starts from (PLAN-20260809-001 WP4d, R5).

    An autonomous sub-agent reads exactly the runtime's relay — the assign that
    admitted it plus its ``context_refs`` originals; the parent node prompt
    (upstream outputs, memory) never leaks in. The orchestrator and every member
    of a declared recipe also read the node task (``request.messages``).
    """

    if team.protocol.orchestration == "autonomous" and member.id != ORCHESTRATOR_ACTOR_ID:
        return seed_messages
    return (*seed_messages, *request.messages)


def member_parent_metadata(
    *,
    team: TeamSpec,
    member: AgentSpec,
    request: CollaborationExecutionRequest,
) -> dict[str, Any]:
    return {
        "session_id": request.session_id,
        "node_key": request.node_key,
        "execution_mode": "team",
        "team_id": team.id,
        "member_id": member.id,
        "workspace_id": team.workspace.id if team.workspace else None,
    }


def member_result_payload(
    *,
    member: AgentSpec,
    subagent_id: str,
    result: InvocationResult,
    content: str,
    drained_tool_calls: int,
    execution_harness: str,
) -> dict[str, Any]:
    return {
        "agent_id": member.id,
        "role": member.role,
        "subagent_id": subagent_id,
        # TEAM communication follows Control's committed content, while the
        # SUBAGENT parent projection separately preserves complete report facts.
        "content": content,
        "summary": content,
        "model_id": result.model_id,
        "stop_reason": result.stop_reason.value,
        "tool_call_count": drained_tool_calls,
        "execution_harness": execution_harness,
        "usage": result.usage.model_dump(),
    }


def tools_for_agent(
    tools: list[ToolSpec] | None,
    agent: AgentSpec,
) -> list[ToolSpec] | None:
    if tools is None:
        if agent.tools:
            raise RuntimeError(
                f"agent {agent.id!r} declares tools but node has no tool provider"
            )
        return None
    if not agent.tools:
        return tools
    tools_by_name = {tool.name: tool for tool in tools}
    missing = sorted(set(agent.tools).difference(tools_by_name))
    if missing:
        raise RuntimeError(
            f"agent {agent.id!r} declares unavailable tool(s): {missing}"
        )
    return [tools_by_name[name] for name in agent.tools]


__all__ = ["NativeTeamMemberResult", "NativeTeamMemberRunner"]
