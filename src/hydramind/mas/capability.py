"""Executed-capability source of truth for native MAS collaboration.

This module is the single authoritative declaration of which
``CollaborationProtocol`` values the runtime *actually executes today* (the
executed envelope, ADR-0009 as amended by ADR-0013). A value the ontology
declares but ``hydramind.mas.protocol_semantics`` does not execute must fail
closed rather than silently degrade to flat fan-out.

Every later capability sprint widens these frozen sets in the same commit that
wires the behavior, so declared capability and executed behavior can never
silently diverge again.
"""

from __future__ import annotations

from hydramind.mas.contracts import (
    AggregationStrategy,
    ArbitrationStrategy,
    CollaborationMode,
    CollaborationProtocol,
    CollaborationTopology,
    TeamSpec,
)

# The executed capability envelope. Keep these as the ONLY place runtime
# capability is declared; widen them only alongside the code that executes them.
# ``CollaborationMode.DEBATE`` is deliberately absent: the runtime has no
# debate scheduler and Control can bind no typed outcome to a multi-round
# debate, so declaring it fails closed (PLAN-20260809-001 WP1 group D;
# the deferred design lives in ``docs/deferred-plans/active/DP-20260815-001.md``).
# ``CollaborationMode.DELEGATION`` is deliberately absent too: it named the
# member-led hub recipe under a second label, so PLAN-20260809-001 WP2b (D1-a)
# retired it from the executed envelope; the enum value stays so a declaration
# can be named and rejected. The member-led recipe itself (``TEAM/COORDINATOR``)
# left the envelope in WP4b (ADR-0013): autonomous orchestration is the
# explicit ``CollaborationProtocol.orchestration`` mode, not a topology label.
# ``CollaborationMode.VOTE`` (with ``AggregationStrategy.VOTE`` and
# ``ArbitrationStrategy.MAJORITY``) left the envelope in WP4c (2026-09-27): no
# centralized design ships voting as a coordination mode, and HydraMind has no
# use case for one. The enum values stay so a declaration is named and rejected;
# if voting is ever needed it is an aggregation option of the declared
# BROADCAST recipe, never a mode with its own scheduling or arbitration.
EXECUTED_MODES: frozenset[CollaborationMode] = frozenset(
    {
        CollaborationMode.TEAM,
    }
)
EXECUTED_TOPOLOGIES: frozenset[CollaborationTopology] = frozenset(
    {
        CollaborationTopology.BROADCAST,
        CollaborationTopology.PIPELINE,
    }
)
EXECUTED_AGGREGATIONS: frozenset[AggregationStrategy] = frozenset(
    {
        AggregationStrategy.COLLECT,
        AggregationStrategy.COORDINATOR_SUMMARY,
    }
)
EXECUTED_ARBITRATIONS: frozenset[ArbitrationStrategy] = frozenset(
    {
        ArbitrationStrategy.COORDINATOR,
        ArbitrationStrategy.NONE,
    }
)
EXECUTED_MODE_TOPOLOGY_PAIRS: frozenset[
    tuple[CollaborationMode, CollaborationTopology]
] = frozenset(
    {
        (CollaborationMode.TEAM, CollaborationTopology.BROADCAST),
        (CollaborationMode.TEAM, CollaborationTopology.PIPELINE),
    }
)
# Workspace artifact/memory refs were removed (S102 execute-or-remove): collaboration
# data flows through the interaction's committed messages, not workspace references,
# so there is no longer any unexecuted workspace capability to gate.


class UnexecutedProtocolError(ValueError):
    """Raised when a TeamSpec declares collaboration capability the runtime cannot honor."""

    def __init__(self, violations: tuple[str, ...]) -> None:
        self.violations = violations
        joined = "; ".join(violations)
        super().__init__(
            "team declares collaboration capability not yet executed by the runtime "
            f"(ADR-0007 dead-surface freeze): {joined}"
        )


def executed_protocol_violations(
    protocol: CollaborationProtocol,
) -> tuple[str, ...]:
    """Return human-readable descriptions of every unexecuted declaration.

    Pure predicate: an empty result means the protocol is fully within the
    executed envelope and is safe to run today. The guard remains live for any
    FUTURE enum value added without a corresponding ``EXECUTED_*`` widening.
    """

    violations: list[str] = []
    if protocol.mode not in EXECUTED_MODES:
        violations.append(f"mode={protocol.mode.value!r} is not executed")
    if protocol.topology not in EXECUTED_TOPOLOGIES:
        violations.append(f"topology={protocol.topology.value!r} is not executed")
    if (
        protocol.mode in EXECUTED_MODES
        and protocol.topology in EXECUTED_TOPOLOGIES
        and (protocol.mode, protocol.topology) not in EXECUTED_MODE_TOPOLOGY_PAIRS
    ):
        violations.append(
            "mode/topology pair "
            f"{protocol.mode.value!r}/{protocol.topology.value!r} is not executed"
        )
    if protocol.aggregation not in EXECUTED_AGGREGATIONS:
        violations.append(
            f"aggregation={protocol.aggregation.value!r} is not executed"
        )
    if protocol.arbitration not in EXECUTED_ARBITRATIONS:
        violations.append(
            f"arbitration={protocol.arbitration.value!r} is not executed"
        )
    return tuple(violations)


def require_executed_team(team: TeamSpec) -> None:
    """Fail closed if ``team`` declares any capability the runtime cannot execute.

    Used at the projection boundary (PlanTaskSpec) and as an executor backstop so a
    hand-authored team cannot silently degrade to flat fan-out.
    """

    violations = executed_protocol_violations(team.protocol)
    if violations:
        raise UnexecutedProtocolError(violations)
