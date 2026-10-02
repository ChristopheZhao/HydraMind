"""Native team interaction payload and trace shaping helpers."""

from __future__ import annotations

import json
from typing import Any

from hydramind.harness.base import (
    InvocationResult,
    Message,
    MessageRole,
    StopReason,
    Usage,
)
from hydramind.mas import (
    AgentSpec,
    AggregationStrategy,
    TeamSpec,
)
from hydramind.mas.coordination_decision import (
    CoordinationConclusion,
    parse_coordination_decision,
)
from hydramind.mas.protocol_outcomes import CoordinatorOutcome
from hydramind.mas.protocol_semantics import MessageFact, ProtocolFacts, outcome_source
from hydramind.observability.event_details import EVENT_DETAIL_SCHEMA_VERSION
from hydramind.orchestration.builtin_prompts.orchestrator import MESSAGE_ID_HEADER_TEMPLATE


def team_detail(team: TeamSpec) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "execution_mode": "team",
        "team_id": team.id,
        "protocol": team.protocol.model_dump(mode="json"),
        "member_ids": [member.id for member in team.members],
    }
    if team.workspace is not None:
        detail["workspace_id"] = team.workspace.id
    return detail


def team_turn_detail(
    *,
    team: TeamSpec,
    member: AgentSpec,
    turn_index: int,
    interaction_id: str,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "interaction_id": interaction_id,
        "turn_index": turn_index,
        "team_id": team.id,
        "role": member.role,
        "topology": team.protocol.topology.value,
    }
    if workspace_id is not None:
        detail["workspace_id"] = workspace_id
    return detail


def team_origin(
    team: TeamSpec,
    member: AgentSpec,
    subagent_id: str,
) -> dict[str, Any]:
    origin: dict[str, Any] = {
        "execution_mode": "team",
        "team_id": team.id,
        "member_id": member.id,
        "subagent_id": subagent_id,
        "subagent_role": member.role,
        "protocol_mode": team.protocol.mode.value,
    }
    if team.workspace is not None:
        origin["workspace_id"] = team.workspace.id
    return origin


def team_member_content(result: dict[str, Any]) -> str:
    return result["content"] or result["summary"] or ""


def member_result_from_durable(
    *,
    agent_id: str,
    role: str,
    content: str,
) -> dict[str, Any]:
    """Reconstruct a member result dict from a durable message (S5b resume).

    A turn completed in a prior attempt is NOT re-run on resume; its
    authoritative content is reloaded from durable state so the aggregation /
    typed-outcome step still sees ALL members' results. ``content`` is the full
    authoritative durable message content.
    """

    return {
        "agent_id": agent_id,
        "role": role,
        "subagent_id": f"resumed-{agent_id}",
        "content": content,
        "summary": "",
        "model_id": "resumed",
        "stop_reason": StopReason.END_TURN.value,
        "tool_call_count": 0,
        "usage": Usage().model_dump(),
        "resumed": True,
    }


def harness_message_from_interaction(message: MessageFact) -> Message:
    """Convert a committed interaction message into a harness-attributed peer message."""

    return Message(
        role=MessageRole.ASSISTANT,
        content=message.content,
        name=message.sender,
    )


def orchestrator_seed_message(message: MessageFact) -> Message:
    """The hub's view of a committed message: its durable id as a header line, then the content.

    ``message.id`` is Control's ``durable_message_id`` (the facts carry it), so
    the id the orchestrator copies into ``context_refs`` is the one Control
    validates at its commit (PLAN-20260809-001 WP4d, R8). Sub-agents read the
    bare content through :func:`harness_message_from_interaction`.
    """

    header = MESSAGE_ID_HEADER_TEMPLATE.format(message_id=message.id)
    return Message(
        role=MessageRole.ASSISTANT,
        content=f"{header}\n{message.content}",
        name=message.sender,
    )


def team_invocation_result(
    *,
    team: TeamSpec,
    orchestrator_role: str,
    results: list[dict[str, Any]],
    protocol_outcome: CoordinatorOutcome | None,
) -> InvocationResult:
    collaboration = team_collaboration_payload(
        team=team,
        orchestrator_role=orchestrator_role,
        results=results,
        protocol_outcome=protocol_outcome,
    )
    payload = {"collaboration": collaboration}
    content = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return InvocationResult(
        provider_id="hydramind-native-team",
        content=content,
        stop_reason=StopReason.END_TURN,
        model_id="team",
        usage=Usage(),
        raw={"mas_team": collaboration},
    )


def team_collaboration_payload(
    *,
    team: TeamSpec,
    orchestrator_role: str,
    results: list[dict[str, Any]],
    protocol_outcome: CoordinatorOutcome | None,
) -> dict[str, Any]:
    return {
        "mode": "team",
        "team_id": team.id,
        "protocol": team.protocol.model_dump(mode="json"),
        "workspace": (
            team.workspace.model_dump(mode="json")
            if team.workspace is not None
            else None
        ),
        "orchestrator_role": orchestrator_role,
        "member_count": len(results),
        "results": results,
        # The wire aggregation IS the typed outcome (one source, WP4a); COLLECT
        # has no typed outcome.
        "aggregation": (
            {"strategy": AggregationStrategy.COLLECT.value}
            if protocol_outcome is None
            else protocol_outcome.as_payload()
        ),
    }


def team_typed_outcome(
    team: TeamSpec, facts: ProtocolFacts
) -> CoordinatorOutcome | None:
    """The TYPED protocol outcome over the committed facts (S5a, WP4a).

    The source messages are the protocol's choice (``outcome_source``): the
    orchestrator message carrying the ``conclude`` — the same choice Control
    recomputes at completion. The S3b builder produces both the durable record
    and the wire payload, so the two stay canonical-consistent. ``None`` for
    COLLECT (no typed outcome).
    """

    sources = outcome_source(team.protocol, tuple(member.id for member in team.members), facts)
    if team.protocol.aggregation is AggregationStrategy.COORDINATOR_SUMMARY:
        if len(sources) != 1:
            raise ValueError("coordinator summary requires a committed orchestrator conclude")
        conclusion = parse_coordination_decision(sources[0].content)
        if not isinstance(conclusion, CoordinationConclusion):
            raise ValueError("orchestrator content is not a conclude decision")
        return CoordinatorOutcome(summary=conclusion.summary)
    return None
