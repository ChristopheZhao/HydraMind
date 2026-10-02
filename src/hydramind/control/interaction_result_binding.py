"""Pure validation of aggregate results against admitted team and child facts."""

from __future__ import annotations

import json

from hydramind.control.interaction_state import (
    CoordinationConclusion,
    DurableInteraction,
    DurableInteractionKind,
    DurableProtocolOutcome,
    parse_coordination_decision,
    protocol_facts,
)
from hydramind.control.models import RuntimeSession
from hydramind.control.workflow_contract import workflow_blueprint_digest
from hydramind.mas.contracts import ORCHESTRATOR_ACTOR_ID, AggregationStrategy, TeamSpec
from hydramind.mas.protocol_outcomes import CoordinatorOutcome
from hydramind.mas.protocol_semantics import outcome_source


def admitted_team_spec(
    session: RuntimeSession,
    *,
    node_key: str,
) -> TeamSpec | None:
    """The admitted ``mas_team`` of a team node, re-validated strictly.

    Returns ``None`` for nodes that admit no team; never invents one. The
    protocol (recipe and orchestration mode) is not durable and is always
    re-read from here — never from a caller's label or a field's presence
    (PLAN-20260809-001 WP4a/WP4b G-01; WP4d G-02 removed the kind label).
    """

    node = session.workflow_blueprint.node_spec(node_key)
    raw_team = node.config.get("mas_team")
    if not isinstance(raw_team, dict) or node.config.get("execution_mode") != "team":
        return None
    return TeamSpec.model_validate_json(json.dumps(raw_team), strict=True)


def admitted_interaction_kind(team: TeamSpec | None) -> DurableInteractionKind:
    """The interaction kind the admitted node fixes: ``team`` iff it admits a ``mas_team``.

    A caller's ``interaction_kind`` label is cross-checked against this at the
    first admission and never selects anything (PLAN-20260809-001 WP4d, G-02).
    """

    return "team" if team is not None else "subagent"


def team_member_ids(team: TeamSpec) -> tuple[str, ...]:
    return tuple(member.id for member in team.members)


def assert_interaction_matches_team(
    team: TeamSpec,
    *,
    team_id: str | None,
    protocol_mode: str | None,
    topology: str | None,
    member_ids: tuple[str, ...],
    workspace_id: str | None,
) -> None:
    """A caller's interaction labels must restate the admitted team, never select a recipe."""

    if (
        team_id != team.id
        or protocol_mode != team.protocol.mode.value
        or topology != team.protocol.topology.value
        or member_ids != team_member_ids(team)
        or workspace_id != (None if team.workspace is None else team.workspace.id)
    ):
        raise ValueError("interaction metadata conflicts with the admitted team")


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
    team = admitted_team_spec(session, node_key=interaction.node_key)
    if team is None:
        raise ValueError("team aggregation requires an admitted mas_team source")
    assert_interaction_matches_team(
        team,
        team_id=interaction.team_id,
        protocol_mode=interaction.protocol_mode,
        topology=interaction.topology,
        member_ids=interaction.member_ids,
        workspace_id=interaction.workspace_id,
    )
    roles = {member.id: member.role for member in team.members}
    if team.protocol.orchestration == "autonomous":
        # The orchestrator's turns run under the node's own role (ADR-0013).
        roles[ORCHESTRATOR_ACTOR_ID] = node.role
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
    # The outcome source is the protocol's choice (WP4a): the orchestrator
    # message carrying the latest ``conclude`` — recomputed from durable
    # content, never the requested outcome.
    sources = outcome_source(team.protocol, team_member_ids(team), protocol_facts(interaction))
    if aggregation is AggregationStrategy.COORDINATOR_SUMMARY:
        if len(sources) != 1:
            raise ValueError("coordinator result source is absent or ambiguous")
        conclusion = parse_coordination_decision(sources[0].content)
        if not isinstance(conclusion, CoordinationConclusion):
            raise ValueError("coordinator result source is not a conclude decision")
        expected = CoordinatorOutcome(summary=conclusion.summary)
        if requested.coordinator != expected:
            raise ValueError("coordinator aggregation conflicts with committed Agent output")
        return
    raise ValueError("admitted aggregation is unsupported")
