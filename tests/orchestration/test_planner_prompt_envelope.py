"""Planner advertisement follows session main authority, not historical TEAM grammar."""

from __future__ import annotations

from hydramind.orchestration.builtin_prompts import planner


def _task_shape():
    return planner._INITIAL_PLAN_RESPONSE_SHAPE["tasks"][0]


def test_planner_prompt_advertises_exactly_the_executed_envelope() -> None:
    shape = _task_shape()
    assert set(shape["execution_mode"].split("|")) == {"direct", "subagent"}
    assert "agent" in shape
    assert "team" not in shape
    assert "recipe_instances" in planner._INITIAL_PLAN_RESPONSE_SHAPE


def test_planner_prompt_advertises_executed_modes_and_not_debate_delegation_or_vote() -> None:
    assert "team" not in _task_shape()
    assert set(_task_shape()["execution_mode"].split("|")) == {"direct", "subagent"}
    for retired in ("debate", "delegation", "vote", "majority", "coordinator_summary"):
        assert retired not in planner.PLANNER_SYSTEM
    assert "orchestration" not in _task_shape()


def test_planner_system_prompt_names_protocol_combination_rules() -> None:
    # Recipe declaration is user-owned; main chooses an instance, never a second hub.
    system = planner.PLANNER_SYSTEM
    assert "single" in system
    assert "Every task must state role and execution_mode" in system
    assert "coordinator_id" not in system
    assert "protocol.orchestration" not in system
    assert "recipe" in system


def test_planner_system_prompt_names_supported_mode_topology_pairs() -> None:
    shape = planner._INITIAL_PLAN_RESPONSE_SHAPE
    assert "team" not in _task_shape()
    assert "entry_requires" in shape["recipe_instances"][0]
    assert "recipe_name" in shape["recipe_instances"][0]
    assert "instance_id" in shape["recipe_instances"][0]
    assert "Supported mode/topology pairs:" not in planner.PLANNER_SYSTEM


def test_planner_prompt_advertises_no_proof_obligation_without_a_producer() -> None:
    shape = _task_shape()
    for field in ("acceptance_criteria", "negative_cases", "verifier_refs"):
        assert field not in shape
        assert field not in planner.PLANNER_SYSTEM
