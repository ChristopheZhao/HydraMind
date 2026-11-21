"""PLAN-20260809-001 WP4a + M3-RETIRE — structural invariants of ``hydramind.mas``.

Three surviving invariants after retiring the legacy TEAM / DurableInteraction runtime:

(a) ``hydramind.mas`` imports nothing from control / orchestration / harness /
    runtime / queue or a vendor SDK (ruling C2).
(b) ``hydramind.control`` and ``hydramind.orchestration`` contain no protocol
    arithmetic — no ``producer_turn_index + 1``/``+ 2`` consumption, no
    ``decisions[-1]`` / ``latest_decision`` enablement, no ``acted_agent_ids``
    enablement, no ``len(turns) != len(members)`` electorate count (WP4d, G-03),
    and no scheduler strategy.
(c) ``hydramind.mas.protocol_semantics`` is pure: its public functions take only
    the admitted protocol, the declared member ids, the frozen facts view and
    plain values — never ``SessionService`` / ``RuntimeSession`` — read no clock,
    randomness or module state, and are deterministic (stop-rule S4).
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from pathlib import Path
from typing import Any

from hydramind.mas import (
    AgentSpec,
    CollaborationProtocol,
    TeamSpec,
    protocol_semantics,
)
from hydramind.mas.coordination_decision import parse_coordination_decision
from hydramind.mas.protocol_semantics import (
    DecisionFact,
    MessageFact,
    ProtocolFacts,
    TurnFact,
    enabled_slots,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "hydramind"
MAS_DIR = SRC / "mas"
CONTROL_DIR = SRC / "control"
ORCHESTRATION_DIR = SRC / "orchestration"
PROTOCOL_SEMANTICS = MAS_DIR / "protocol_semantics.py"

LEAD = "orchestrator"
WRITER = "writer"
REVIEWER = "reviewer"
MEMBERS = (WRITER, REVIEWER)

MAS_FORBIDDEN_IMPORT_PREFIXES = (
    "hydramind.control",
    "hydramind.harness",
    "hydramind.runtime",
    "hydramind.orchestration",
    "hydramind.queue",
    "anthropic",
    "openai",
    "claude_agent_sdk",
)

# (b) protocol arithmetic that must never re-enter Control / Orchestration.
PROTOCOL_ARITHMETIC_PATTERNS = {
    "producer_turn_index + N": re.compile(r"producer_turn_index\s*\+\s*\d"),
    "turn_index +/- N": re.compile(r"\bturn_index\s*[+-]\s*\d"),
    "decisions[-1]": re.compile(r"decisions\[-1\]"),
    "latest_decision": re.compile(r"latest_decision"),
    "acted_agent_ids": re.compile(r"acted_agent_ids"),
    "len(turns) != len(members)": re.compile(
        r"len\([^()]*turns[^()]*\)\s*!=\s*len\([^()]*members[^()]*\)"
    ),
    "scheduler strategy": re.compile(r"select_strategy|SchedulingStrategy|hydramind\.kernel"),
}

# (c) the only parameter annotations a pure protocol function may declare.
PURE_PARAMETER_ANNOTATIONS = {
    "CollaborationProtocol",
    "CoordinationDecision",
    "ProtocolFacts",
    "int",
    "str",
    "tuple[str, ...]",
}
STATEFUL_TYPE_TOKENS = ("Durable", "Session", "Runtime", "Store", "Service", "Interaction")
PURE_MODULE_IMPORT_PREFIXES = ("__future__", "typing", "hydramind.mas.")
PURE_MODULE_LEVEL_NAMES = {"COMPLETED", "__all__"}


def _assign(target: str) -> str:
    return json.dumps({"action": "assign", "target_member": target, "rationale": "delegate"})


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _python_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))


# --- (a) hydramind.mas imports no layer ------------------------------------------


def test_mas_package_imports_no_control_orchestration_harness_or_runtime() -> None:
    violations = [
        f"{path.relative_to(SRC)}: imports {module}"
        for path in _python_files(MAS_DIR)
        for module in sorted(_imported_modules(path))
        if module.startswith(MAS_FORBIDDEN_IMPORT_PREFIXES)
    ]
    assert violations == []


# --- (b) no protocol arithmetic in Control / Orchestration ------------------------


def test_control_and_orchestration_carry_no_protocol_arithmetic() -> None:
    violations: list[str] = []
    for path in _python_files(CONTROL_DIR) + _python_files(ORCHESTRATION_DIR):
        source = path.read_text(encoding="utf-8")
        for label, pattern in PROTOCOL_ARITHMETIC_PATTERNS.items():
            for match in pattern.finditer(source):
                line = source.count("\n", 0, match.start()) + 1
                violations.append(f"{path.relative_to(SRC)}:{line}: {label}")
    assert violations == [], (
        "protocol semantics (consumption, enablement, completion) belong to "
        "hydramind.mas.protocol_semantics; Control and Orchestration only call it"
    )


# --- (c) protocol_semantics is pure ------------------------------------------------


def _public_functions() -> dict[str, Any]:
    return {
        name: getattr(protocol_semantics, name)
        for name in protocol_semantics.__all__
        if inspect.isfunction(getattr(protocol_semantics, name))
    }


def test_protocol_semantics_functions_accept_only_neutral_inputs() -> None:
    functions = _public_functions()
    assert set(functions) == {
        "admissible_decision",
        "enabled_slots",
        "is_complete",
        "outcome_source",
        "reply_target",
    }
    violations: list[str] = []
    for name, function in functions.items():
        for parameter in inspect.signature(function).parameters.values():
            annotation = parameter.annotation
            if annotation not in PURE_PARAMETER_ANNOTATIONS or any(
                token in annotation for token in STATEFUL_TYPE_TOKENS if token != "Interaction"
            ):
                violations.append(f"{name}({parameter.name}: {annotation})")
    assert violations == []


def test_protocol_semantics_module_reads_no_clock_randomness_or_state() -> None:
    imported = _imported_modules(PROTOCOL_SEMANTICS)
    assert all(module.startswith(PURE_MODULE_IMPORT_PREFIXES) for module in imported), imported
    tree = ast.parse(PROTOCOL_SEMANTICS.read_text(encoding="utf-8"))
    module_level_targets = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert module_level_targets <= PURE_MODULE_LEVEL_NAMES
    assert not any(isinstance(node, (ast.Global, ast.Nonlocal)) for node in ast.walk(tree))


def _adaptive_facts(interaction_id: str = "i") -> ProtocolFacts:
    assign_content = _assign(WRITER)
    return ProtocolFacts(
        turns=(TurnFact(0, LEAD, "completed", "d0"), TurnFact(1, WRITER, "completed", "d1")),
        messages=(
            MessageFact(f"msg-{interaction_id}-0-{LEAD}", LEAD, 0, assign_content),
            MessageFact(f"msg-{interaction_id}-1-{WRITER}", WRITER, 1, "evidence"),
        ),
        decisions=(DecisionFact(0, LEAD, "assign", WRITER, (), "digest-0"),),
    )


def _recipe(topology: str) -> TeamSpec:
    if topology == "autonomous":
        protocol = CollaborationProtocol(
            orchestration="autonomous",
            mode="team",
            topology="broadcast",
            aggregation="coordinator_summary",
        )
    else:
        protocol = CollaborationProtocol(mode="team", topology=topology, aggregation="collect")
    return TeamSpec(
        id="hub-team",
        members=tuple(AgentSpec(id=member, role=member) for member in MEMBERS),
        protocol=protocol,
    )


def test_protocol_semantics_functions_are_deterministic_over_equal_facts() -> None:
    protocol = _recipe("autonomous").protocol
    first, second = _adaptive_facts(), _adaptive_facts()
    assert first == second and first is not second
    decision = parse_coordination_decision(_assign(REVIEWER))
    calls: list[tuple[Any, ...]] = [
        (protocol_semantics.enabled_slots, protocol, MEMBERS),
        (protocol_semantics.is_complete, protocol, MEMBERS),
        (protocol_semantics.outcome_source, protocol, MEMBERS),
    ]
    for function, *prefix in calls:
        assert function(*prefix, first) == function(*prefix, second)
    assert protocol_semantics.reply_target(protocol, first, 1, WRITER) == (
        protocol_semantics.reply_target(protocol, second, 1, WRITER)
    )
    assert protocol_semantics.admissible_decision(protocol, MEMBERS, first, LEAD, decision) == (
        protocol_semantics.admissible_decision(protocol, MEMBERS, second, LEAD, decision)
    )
    assert first == _adaptive_facts()


def test_enabled_sets_are_multi_element_for_declared_recipes_and_singleton_for_pipeline() -> None:
    empty = ProtocolFacts()
    assert enabled_slots(_recipe("broadcast").protocol, MEMBERS, empty) == frozenset(MEMBERS)
    assert enabled_slots(_recipe("pipeline").protocol, MEMBERS, empty) == frozenset({MEMBERS[0]})
    assert enabled_slots(_recipe("autonomous").protocol, MEMBERS, empty) == frozenset({LEAD})
