"""Native multi-agent collaboration contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ORCHESTRATOR_ACTOR_ID = "orchestrator"
"""Reserved actor id of the session orchestrator's own team turns (ADR-0013); never a roster member."""

OrchestrationMode = Literal["declared", "autonomous"]
"""How a team's trajectory is fixed: by the declared recipe, or by the orchestrator's decisions."""


class CollaborationMode(StrEnum):
    """Execution shape for a native MAS team.

    ``DELEGATION``, ``DEBATE`` and ``VOTE`` stay declared so they can be named
    and rejected, but none is executed (``hydramind.mas.capability``):
    ``DELEGATION`` was the member-led hub recipe under a second label
    (PLAN-20260809-001 WP2b, D1-a), retired with it in WP4b; ``VOTE`` left the
    executed envelope in WP4c (voting, if ever needed, is an aggregation option
    of the declared BROADCAST recipe, not a mode).
    """

    TEAM = "team"
    DELEGATION = "delegation"
    DEBATE = "debate"
    VOTE = "vote"


class CollaborationTopology(StrEnum):
    """Message routing shape among the roster of a declared recipe."""

    BROADCAST = "broadcast"
    PIPELINE = "pipeline"


class AggregationStrategy(StrEnum):
    """How member results are combined."""

    COLLECT = "collect"
    COORDINATOR_SUMMARY = "coordinator_summary"
    VOTE = "vote"


class ArbitrationStrategy(StrEnum):
    """Who resolves conflicting member outputs."""

    COORDINATOR = "coordinator"
    MAJORITY = "majority"
    NONE = "none"


class WorkspaceScope(StrEnum):
    """Visibility boundary for shared team context."""

    TASK = "task"
    SESSION = "session"
    TEAM = "team"


class AgentSpec(BaseModel):
    """One role-bearing native MAS participant."""

    model_config = ConfigDict(frozen=True)

    id: str
    role: str
    description: str = ""
    instructions: str = ""
    prompt_ref: str | None = None
    tools: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id", "role")
    @classmethod
    def _non_empty_identifier(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("agent identifiers and roles must not be empty")
        return text

    @field_validator("tools")
    @classmethod
    def _unique_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_non_empty_strings(value, field_name="tools")


class CollaborationProtocol(BaseModel):
    """Typed collaboration policy for a native MAS team.

    ``orchestration`` is stated, never inferred (ADR-0013): ``declared`` runs the
    fixed recipe (TEAM/BROADCAST, TEAM/PIPELINE); ``autonomous``
    has the session orchestrator assign one roster member at a time and conclude
    (``coordinator_summary``), over ``broadcast`` (every member reachable).
    """

    model_config = ConfigDict(frozen=True)

    orchestration: OrchestrationMode = "declared"
    mode: CollaborationMode = CollaborationMode.TEAM
    topology: CollaborationTopology = CollaborationTopology.BROADCAST
    aggregation: AggregationStrategy = AggregationStrategy.COLLECT
    arbitration: ArbitrationStrategy = ArbitrationStrategy.COORDINATOR
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_protocol_consistency(self) -> Self:
        if self.orchestration == "autonomous":
            if self.mode is not CollaborationMode.TEAM:
                raise ValueError("autonomous orchestration requires mode=team")
            if self.topology is not CollaborationTopology.BROADCAST:
                raise ValueError("autonomous orchestration requires topology=broadcast")
            if self.aggregation is not AggregationStrategy.COORDINATOR_SUMMARY:
                raise ValueError(
                    "autonomous orchestration requires aggregation=coordinator_summary"
                )
        elif self.aggregation is AggregationStrategy.COORDINATOR_SUMMARY:
            raise ValueError(
                "coordinator_summary aggregation requires orchestration=autonomous"
            )

        return self


class SharedWorkspace(BaseModel):
    """Lightweight shared-context marker available to a team.

    Collaboration data flows through the interaction's committed messages, not
    through artifact/memory references on the workspace, so those fields were
    removed (S102 execute-or-remove). The workspace remains a scoped
    identity/metadata marker.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    scope: WorkspaceScope = WorkspaceScope.TASK
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id_not_blank(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("workspace id must not be empty")
        return text


class TeamSpec(BaseModel):
    """First-class native MAS team contract: the roster of sub-agents the orchestrator drives."""

    model_config = ConfigDict(frozen=True)

    id: str
    members: tuple[AgentSpec, ...]
    protocol: CollaborationProtocol = Field(default_factory=CollaborationProtocol)
    workspace: SharedWorkspace | None = None
    tools: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _team_id_not_blank(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("team id must not be empty")
        return text

    @field_validator("tools")
    @classmethod
    def _unique_team_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_non_empty_strings(value, field_name="team tools")

    @model_validator(mode="after")
    def _validate_team(self) -> Self:
        if not self.members:
            raise ValueError("team must include at least one member")
        member_ids = [member.id for member in self.members]
        duplicates = sorted({item for item in member_ids if member_ids.count(item) > 1})
        if duplicates:
            raise ValueError(f"duplicate team member id(s): {duplicates}")
        if ORCHESTRATOR_ACTOR_ID in member_ids:
            raise ValueError(
                f"member id {ORCHESTRATOR_ACTOR_ID!r} is reserved for the session orchestrator"
            )
        if (
            self.protocol.mode is CollaborationMode.DEBATE
            and len(self.members) < 2
        ):
            raise ValueError(
                f"{self.protocol.mode.value} mode requires at least 2 members"
            )
        if self.tools:
            allowed = set(self.tools)
            for member in self.members:
                unknown = sorted(set(member.tools).difference(allowed))
                if unknown:
                    raise ValueError(
                        f"member {member.id!r} declares tool(s) outside team tools: {unknown}"
                    )
        return self

    def declared_tools(self) -> tuple[str, ...]:
        """Return team and member tools without duplicates, preserving order."""

        tools: list[str] = []
        for tool in self.tools:
            if tool not in tools:
                tools.append(tool)
        for member in self.members:
            for tool in member.tools:
                if tool not in tools:
                    tools.append(tool)
        return tuple(tools)


def _unique_non_empty_strings(
    values: tuple[str, ...],
    *,
    field_name: str,
) -> tuple[str, ...]:
    normalized: list[str] = []
    for item in values:
        text = item.strip()
        if not text:
            raise ValueError(f"{field_name} must not contain empty values")
        if text in normalized:
            raise ValueError(f"{field_name} must not contain duplicates: {text!r}")
        normalized.append(text)
    return tuple(normalized)
