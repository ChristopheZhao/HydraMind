"""Pure validation of aggregate results against admitted team and child facts."""

from __future__ import annotations

import json

from hydramind.control.interaction_state import (
    CoordinationConclusion,
    DurableInteraction,
    DurableProtocolOutcome,
    parse_coordination_decision,
)
from hydramind.control.models import RuntimeSession
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.mas.contracts import AggregationStrategy, CollaborationTopology, TeamSpec
from hydramind.mas.protocol_outcomes import (
    CoordinatorOutcome,
    build_vote_outcome,
    member_vote_record,
)


def admitted_team_spec(
    session: RuntimeSession,
    interaction: DurableInteraction,
) -> TeamSpec | None:
    """The admitted ``mas_team`` of a team interaction, re-validated strictly.

    Returns ``None`` for subagent interactions and for nodes that admit no
    team; never invents one. Protocol identity (``coordinator_id`` in
    particular) is not durable and is always re-read from here.
    """

    if interaction.interaction_kind != "team":
        return None
    node = session.workflow_blueprint.node_spec(interaction.node_key)
    raw_team = node.config.get("mas_team")
    if not isinstance(raw_team, dict) or node.config.get("execution_mode") != "team":
        return None
    return TeamSpec.model_validate_json(json.dumps(raw_team), strict=True)


def is_adaptive_coordinator_interaction(interaction: DurableInteraction) -> bool:
    """True for the centralized adaptive recipes (topology COORDINATOR)."""

    return (
        interaction.interaction_kind == "team"
        and interaction.topology == CollaborationTopology.COORDINATOR.value
    )


def adaptive_coordinator_id(
    session: RuntimeSession,
    interaction: DurableInteraction,
) -> str | None:
    """The admitted coordinator of an adaptive interaction, else ``None``.

    Raises when the interaction claims the COORDINATOR topology but the admitted
    team does not declare one: an adaptive interaction without a coordinator
    has no decision source and must not be executed.
    """

    if not is_adaptive_coordinator_interaction(interaction):
        return None
    team = admitted_team_spec(session, interaction)
    if (
        team is None
        or team.id != interaction.team_id
        or team.protocol.topology is not CollaborationTopology.COORDINATOR
        or team.protocol.coordinator_id is None
        or team.protocol.coordinator_id not in interaction.member_ids
    ):
        raise ValueError("adaptive interaction has no admitted coordinator")
    return team.protocol.coordinator_id


def validate_interaction_result_binding(
    session: RuntimeSession,
    interaction: DurableInteraction,
    requested: DurableProtocolOutcome | None,
) -> None:
    if workflow_blueprint_digest(session.workflow_blueprint) != session.workflow_digest:
        raise ValueError("admitted workflow digest is inconsistent")
    node = session.workflow_blueprint.node_spec(interaction.node_key)
    if interaction.interaction_kind == "subagent":
        if (
            requested is not None
            or node.config.get("mas_team") is not None
            or node.config.get("execution_mode") == "team"
            or any(
                value is not None
                for value in (
                    interaction.team_id,
                    interaction.protocol_mode,
                    interaction.topology,
                    interaction.workspace_id,
                )
            )
        ):
            raise ValueError("subagent interaction cannot supply a team aggregation")
        return
    raw_team = node.config.get("mas_team")
    if not isinstance(raw_team, dict) or node.config.get("execution_mode") != "team":
        raise ValueError("team aggregation requires an admitted mas_team source")
    team = TeamSpec.model_validate_json(json.dumps(raw_team), strict=True)
    if (
        interaction.team_id != team.id
        or interaction.protocol_mode != team.protocol.mode.value
        or interaction.topology != team.protocol.topology.value
        or interaction.member_ids != tuple(member.id for member in team.members)
        or interaction.workspace_id != (None if team.workspace is None else team.workspace.id)
    ):
        raise ValueError("interaction metadata conflicts with the admitted team")
    roles = {member.id: member.role for member in team.members}
    for turn in interaction.turns:
        if (
            turn.agent_id not in roles
            or turn.admitted_outcome is None
            or turn.admitted_outcome.report.agent_id != roles[turn.agent_id]
        ):
            raise ValueError("child producer role conflicts with the admitted member")
    aggregation = team.protocol.aggregation
    if aggregation is AggregationStrategy.COLLECT:
        if requested is not None:
            raise ValueError("collect interaction cannot supply a typed aggregation")
        return
    if requested is None:
        raise ValueError("admitted team requires a typed aggregation")
    adaptive = is_adaptive_coordinator_interaction(interaction)
    if not adaptive and len(interaction.turns) != len(team.members):
        raise ValueError("protected aggregation requires one committed turn per member")
    messages = sorted(interaction.messages, key=lambda message: message.turn_index)
    if aggregation is AggregationStrategy.COORDINATOR_SUMMARY:
        # PLAN-20260809-001 WP2a: the summary source is the coordinator message
        # that carries the latest recorded ``conclude`` decision, recomputed
        # from durable content (PLAN-002 pattern) — not "the one coordinator
        # message" and never the requested outcome itself.
        latest = interaction.latest_decision()
        if latest is None or latest.kind != "conclude":
            raise ValueError("coordinator result source is absent or ambiguous")
        message = interaction.message_by_id(
            f"msg-{interaction.id}-{latest.producer_turn_index}-{latest.producer_agent_id}"
        )
        if (
            message is None
            or message.sender != team.protocol.coordinator_id
            or message.turn_index != latest.producer_turn_index
        ):
            raise ValueError("coordinator result source is absent or ambiguous")
        conclusion = parse_coordination_decision(message.content)
        if not isinstance(conclusion, CoordinationConclusion):
            raise ValueError("coordinator result source is not a conclude decision")
        expected = CoordinatorOutcome(
            coordinator_id=team.protocol.coordinator_id,
            summary=conclusion.summary,
        )
        if requested.vote is not None or requested.coordinator != expected:
            raise ValueError("coordinator aggregation conflicts with committed Agent output")
        return
    if aggregation is AggregationStrategy.VOTE:
        if not team.protocol.vote_options:
            raise ValueError("vote aggregation requires admitted explicit options")
        if len(messages) != len(team.members) or len({m.sender for m in messages}) != len(messages):
            raise ValueError("vote aggregation requires one committed ballot per member")
        expected_vote = build_vote_outcome(
            [
                member_vote_record(
                    agent_id=message.sender,
                    raw=message.content,
                    declared_options=team.protocol.vote_options,
                )
                for message in messages
            ],
            arbitration=team.protocol.arbitration,
            declared_options=team.protocol.vote_options,
        )
        if expected_vote.tie:
            raise ValueError("tied vote aggregation has no admitted arbitration decision")
        if requested.coordinator is not None or requested.vote != expected_vote:
            raise ValueError("vote aggregation conflicts with committed ballots")
        return
    raise ValueError("admitted aggregation is unsupported")
