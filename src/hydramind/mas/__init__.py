"""Native MAS primitives for team collaboration."""

from hydramind.mas.capability import (
    EXECUTED_MODE_TOPOLOGY_PAIRS,
    UnexecutedProtocolError,
    executed_protocol_violations,
    require_executed_team,
)
from hydramind.mas.contracts import (
    ORCHESTRATOR_ACTOR_ID,
    AgentSpec,
    AggregationStrategy,
    ArbitrationStrategy,
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    OrchestrationMode,
    SharedWorkspace,
    TeamSpec,
    WorkspaceScope,
)
from hydramind.mas.protocol_outcomes import (
    PROTOCOL_OUTCOME_SCHEMA_VERSION,
    CoordinatorOutcome,
)

__all__ = [
    "EXECUTED_MODE_TOPOLOGY_PAIRS",
    "ORCHESTRATOR_ACTOR_ID",
    "PROTOCOL_OUTCOME_SCHEMA_VERSION",
    "AgentSpec",
    "AggregationStrategy",
    "ArbitrationStrategy",
    "CollaborationMode",
    "CollaborationProtocol",
    "CollaborationTopology",
    "CoordinatorOutcome",
    "OrchestrationMode",
    "SharedWorkspace",
    "TeamSpec",
    "UnexecutedProtocolError",
    "WorkspaceScope",
    "executed_protocol_violations",
    "require_executed_team",
]
