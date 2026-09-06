"""Pure validation of aggregate results against admitted team and child facts."""

from __future__ import annotations

import json

from hydramind.control.interaction_state import DurableInteraction, DurableProtocolOutcome
from hydramind.control.models import RuntimeSession
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.mas.contracts import AggregationStrategy, TeamSpec
from hydramind.mas.protocol_outcomes import (
    CoordinatorOutcome,
    build_vote_outcome,
    member_vote_record,
)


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
    if len(interaction.turns) != len(team.members):
        raise ValueError("protected aggregation requires one committed turn per member")
    messages = sorted(interaction.messages, key=lambda message: message.turn_index)
    if aggregation is AggregationStrategy.COORDINATOR_SUMMARY:
        coordinator_messages = [
            message for message in messages if message.sender == team.protocol.coordinator_id
        ]
        if len(coordinator_messages) != 1:
            raise ValueError("coordinator result source is absent or ambiguous")
        expected = CoordinatorOutcome(
            coordinator_id=team.protocol.coordinator_id,
            summary=coordinator_messages[0].content,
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
