"""Built-in coordination prompt for the orchestrator's turns inside an autonomous team.

ADR-0013: the session orchestrator is the only hub; its own episode produces a
team node's ``assign``/``conclude`` turns under the node's role and instructions
plus this contract. The decision shape the typed projection parses
(``hydramind.mas.coordination_decision``) is stated here and nowhere else.
"""

from __future__ import annotations

from hydramind.mas.contracts import TeamSpec

MESSAGE_ID_HEADER_TEMPLATE = "[message id: {message_id}]"
"""First line of every committed team message the orchestrator reads: its durable id.

The id is Control's ``durable_message_id`` of that message (PLAN-20260809-001
WP4d, R8); ``context_refs`` may name only ids shown in these headers.
"""

ORCHESTRATOR_COORDINATION_TEMPLATE = (
    "You orchestrate team {team_id!r}. Its sub-agents are leaf executors: {roster}. "
    "Every committed team message you read starts with the line {header_example} "
    "giving that message's id; context_refs may name only ids shown in those headers. "
    "Each of your turns must be exactly one JSON object and nothing else. "
    '{{"assignment": {{"target": "<sub-agent id>", "instruction": "<what to do>", '
    '"expected_output": "<optional>", "context_refs": ["<message id from a header>"]}}}} '
    "hands ONE sub-agent ONE instruction; it reads this assignment and "
    "the referenced messages only, and its result returns to you. "
    '{{"conclude": {{"summary": "<final result>"}}}} ends the team work. '
    "Name only the listed sub-agent ids; nothing else is a decision."
)


def render_orchestrator_instructions(node_instructions: str, team: TeamSpec) -> str:
    """The node's own instructions followed by the coordination contract for ``team``."""

    roster = "; ".join(
        f"{member.id} ({member.role}{': ' + member.description if member.description else ''})"
        for member in team.members
    )
    coordination = ORCHESTRATOR_COORDINATION_TEMPLATE.format(
        team_id=team.id,
        roster=roster,
        header_example=MESSAGE_ID_HEADER_TEMPLATE.format(message_id="<id>"),
    )
    return f"{node_instructions}\n\n{coordination}" if node_instructions else coordination


__all__ = [
    "MESSAGE_ID_HEADER_TEMPLATE",
    "ORCHESTRATOR_COORDINATION_TEMPLATE",
    "render_orchestrator_instructions",
]
