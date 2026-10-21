"""S95 / DEV-27: the planner prompt advertises ONLY the executed envelope.

The advertised collaboration protocol values must derive from the single
``hydramind.mas.capability.EXECUTED_*`` source of truth so the prompt and the
runtime can never drift (a frozen value advertised as available would invite the
planner to emit a TeamSpec the runtime fails closed on).
"""

from __future__ import annotations

from hydramind.mas.capability import (
    EXECUTED_AGGREGATIONS,
    EXECUTED_ARBITRATIONS,
    EXECUTED_MODE_TOPOLOGY_PAIRS,
    EXECUTED_MODES,
    EXECUTED_TOPOLOGIES,
)
from hydramind.orchestration.builtin_prompts import planner


def _advertised_protocol() -> dict[str, str]:
    return planner._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]["team"]["protocol"]


def test_planner_prompt_advertises_exactly_the_executed_envelope() -> None:
    protocol = _advertised_protocol()
    assert set(protocol["mode"].split("|")) == {m.value for m in EXECUTED_MODES}
    assert set(protocol["topology"].split("|")) == {t.value for t in EXECUTED_TOPOLOGIES}
    assert set(protocol["aggregation"].split("|")) == {
        a.value for a in EXECUTED_AGGREGATIONS
    }
    assert set(protocol["arbitration"].split("|")) == {
        a.value for a in EXECUTED_ARBITRATIONS
    }


def test_planner_prompt_advertises_executed_modes_and_not_debate_delegation_or_vote() -> None:
    protocol = _advertised_protocol()
    # The planner advertises exactly the executed modes — derived from EXECUTED_*.
    # DEBATE left the executed envelope (PLAN-20260809-001 WP1 group D),
    # DELEGATION followed (WP2b, D1-a) and VOTE left in WP4c; none may be
    # offered to the model anywhere in the prompt surface.
    assert set(protocol["mode"].split("|")) == {"team"}
    assert "debate" not in protocol["mode"].split("|")
    assert "debate" not in planner.PLANNER_SYSTEM
    assert "delegation" not in protocol["mode"].split("|")
    assert "delegation" not in planner.PLANNER_SYSTEM
    assert "vote" not in protocol["mode"].split("|")
    assert "vote" not in protocol["aggregation"].split("|")
    assert "majority" not in protocol["arbitration"].split("|")
    assert "vote" not in planner.PLANNER_SYSTEM
    assert "majority" not in planner.PLANNER_SYSTEM
    # PIPELINE (S94) remains advertised; the member-led coordinator topology
    # left the envelope in WP4b (ADR-0013) and is replaced by the explicit
    # orchestration mode, which the planner must state.
    assert "coordinator" not in protocol["topology"].split("|")
    assert "pipeline" in protocol["topology"]
    assert "coordinator_summary" in protocol["aggregation"]
    assert set(protocol["orchestration"].split("|")) == {"declared", "autonomous"}


def test_planner_system_prompt_names_protocol_combination_rules() -> None:
    system = planner.PLANNER_SYSTEM
    assert (
        "autonomous orchestration requires mode=team, topology=broadcast and "
        "aggregation=coordinator_summary"
    ) in system
    assert "coordinator_summary requires orchestration=autonomous" in system
    assert "coordinator_id" not in system
    # WP1 group A: the prompt states that role / execution_mode / protocol axes
    # are required and never defaulted at ingestion; WP4b adds the orchestration mode.
    assert "Every task must state role and execution_mode" in system
    assert (
        "protocol.orchestration, mode, topology, aggregation and arbitration explicitly"
    ) in system


def test_planner_system_prompt_names_supported_mode_topology_pairs() -> None:
    expected = {
        f"{mode.value}/{topology.value}"
        for mode, topology in EXECUTED_MODE_TOPOLOGY_PAIRS
    }
    marker = "Supported mode/topology pairs: "
    supported = planner.PLANNER_SYSTEM.split(marker, 1)[1].split(".", 1)[0]

    assert set(supported.split("|")) == expected


def test_planner_prompt_advertises_no_proof_obligation_without_a_producer() -> None:
    """A field the planner is invited to fill must not be refused at admission.

    acceptance_criteria, negative_cases and free verifier_refs create proof
    obligations no verifier produces, so a plan that follows the prompt would be
    refused before its first node runs.
    """

    task_shape = planner._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]
    for field in ("acceptance_criteria", "negative_cases", "verifier_refs"):
        assert field not in task_shape
        assert field not in planner.PLANNER_SYSTEM
