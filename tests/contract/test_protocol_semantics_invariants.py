"""PLAN-20260809-001 WP4a — structural invariants of the protocol-semantics relocation.

Successor of the retired ``tests/kernel/test_kernel_boundaries.py`` (S91 / DEV-26):
the pure protocol semantics of the executed native MAS recipes now live in
``hydramind.mas.protocol_semantics`` (ruling C1), and native team execution is
wired to THAT module instead of ``hydramind.kernel``. Four invariants:

(a) ``hydramind.mas`` imports nothing from control / orchestration / harness /
    runtime / queue or a vendor SDK (ruling C2).
(b) ``hydramind.control`` and ``hydramind.orchestration`` contain no protocol
    arithmetic — no ``producer_turn_index + 1``/``+ 2`` consumption, no
    ``decisions[-1]`` / ``latest_decision`` enablement, no ``acted_agent_ids``
    enablement, no ``len(turns) != len(members)`` electorate count (WP4d, G-03),
    no scheduler strategy — and reach enablement, reply edges,
    admissibility, completion and the outcome source ONLY through calls into
    ``protocol_semantics`` (ruling D1; DEV-26 wiring successor).
(c) ``protocol_semantics`` is pure: its public functions take only the admitted
    protocol, the declared member ids, the frozen facts view and plain values —
    never ``DurableInteraction`` / ``SessionService`` / ``RuntimeSession`` — read
    no clock, randomness or module state, and are deterministic (stop-rule S4).
(d) All three executed recipes (declared TEAM/BROADCAST, TEAM/PIPELINE and
    autonomous TEAM, whose hub is the orchestrator's own turn, ADR-0013;
    VOTE/BROADCAST left the envelope in WP4c) resolve enablement and completion
    through ``protocol_semantics`` alone, in the orchestration runtime and in
    Control — and Control's admission asks ``enabled_slots`` for every one of
    them, declared recipes included (WP4d, G-03).
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path
from typing import Any

import pytest

from hydramind.control import session_durable_interactions
from hydramind.control.interaction_state import InteractionStatus, protocol_facts
from hydramind.control.workflow_contract import WorkflowAdmissionError
from hydramind.mas import (
    AgentSpec,
    CollaborationProtocol,
    TeamSpec,
    protocol_semantics,
)
from hydramind.mas.protocol_semantics import (
    DecisionFact,
    MessageFact,
    ProtocolFacts,
    TurnFact,
    enabled_slots,
    is_complete,
)
from hydramind.orchestration import collaboration_runtime
from hydramind.orchestration.collaboration_interaction import team_typed_outcome
from hydramind.orchestration.collaboration_runtime import NativeTeamInteractionRuntime
from tests.control.test_plan001_coordination_decision import (
    LEAD,
    MEMBERS,
    REVIEWER,
    WRITER,
    act,
    admit,
    assign,
    conclude,
    load_historical_hub,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "hydramind"
MAS_DIR = SRC / "mas"
CONTROL_DIR = SRC / "control"
ORCHESTRATION_DIR = SRC / "orchestration"
PROTOCOL_SEMANTICS = MAS_DIR / "protocol_semantics.py"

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

# (b) protocol arithmetic that used to live in Control / Orchestration.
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
# (b) the ONLY way enablement / edges / completion / outcome reach the two layers.
REQUIRED_PROTOCOL_SEMANTICS_CALLS = {
    CONTROL_DIR / "session_durable_interactions.py": {
        "admissible_decision",
        "enabled_slots",
        "is_complete",
        "reply_target",
    },
    CONTROL_DIR / "interaction_result_binding.py": {"outcome_source"},
    ORCHESTRATION_DIR / "collaboration_runtime.py": {"enabled_slots", "reply_target"},
    ORCHESTRATION_DIR / "collaboration_interaction.py": {"outcome_source"},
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


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _imported_names_from(path: Path, module: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names.update(alias.name for alias in node.names)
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


def test_control_and_orchestration_reach_semantics_only_through_protocol_semantics() -> None:
    # DEV-26 successor: native team execution drives turns through the pure
    # protocol module, and Control checks the very same functions.
    missing = {
        str(path.relative_to(SRC)): sorted(
            required - _imported_names_from(path, "hydramind.mas.protocol_semantics")
        )
        for path, required in REQUIRED_PROTOCOL_SEMANTICS_CALLS.items()
    }
    assert {path: names for path, names in missing.items() if names} == {}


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
    assign_content = assign(WRITER)
    return ProtocolFacts(
        turns=(TurnFact(0, LEAD, "completed", "d0"), TurnFact(1, WRITER, "completed", "d1")),
        messages=(
            MessageFact(f"msg-{interaction_id}-0-{LEAD}", LEAD, 0, assign_content),
            MessageFact(f"msg-{interaction_id}-1-{WRITER}", WRITER, 1, "evidence"),
        ),
        decisions=(DecisionFact(0, LEAD, "assign", WRITER, (), "digest-0"),),
    )


def test_protocol_semantics_functions_are_deterministic_over_equal_facts() -> None:
    protocol = _recipe("autonomous").protocol
    first, second = _adaptive_facts(), _adaptive_facts()
    assert first == second and first is not second
    decision = protocol_semantics_decision()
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
    # The inputs are frozen: nothing was mutated by the calls.
    assert first == _adaptive_facts()


def protocol_semantics_decision() -> Any:
    from hydramind.mas.coordination_decision import parse_coordination_decision

    return parse_coordination_decision(assign(REVIEWER))


# --- (d) three recipes, one source -------------------------------------------------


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


EXECUTED_RECIPES = (
    pytest.param(_recipe("broadcast"), id="team/broadcast"),
    pytest.param(_recipe("pipeline"), id="team/pipeline"),
    pytest.param(_recipe("autonomous"), id="team/autonomous"),
)


def _autonomous(team: TeamSpec) -> bool:
    return team.protocol.orchestration == "autonomous"


def _runtime(team: TeamSpec) -> NativeTeamInteractionRuntime:
    # ADR-0013: the autonomous hub is the orchestrator's own turn under the
    # node's role; ``LEAD`` is the reserved actor id.
    return NativeTeamInteractionRuntime(
        team=team,
        interaction_id="interaction-exec",
        orchestrator=AgentSpec(id=LEAD, role=LEAD) if _autonomous(team) else None,
    )


def _content_for(team: TeamSpec, actor: str, step: int) -> str:
    if _autonomous(team):
        if actor != LEAD:
            return f"{actor} evidence"
        return assign(WRITER) if step == 0 else conclude("done")
    return f"{actor} output"


@pytest.mark.parametrize("team", EXECUTED_RECIPES)
def test_runtime_resolves_every_step_of_every_recipe_through_protocol_semantics(
    team: TeamSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved: list[frozenset[str]] = []
    original = collaboration_runtime.enabled_slots

    def recording(protocol: Any, members: Any, facts: Any) -> frozenset[str]:
        enabled = original(protocol, members, facts)
        resolved.append(enabled)
        return enabled

    monkeypatch.setattr(collaboration_runtime, "enabled_slots", recording)
    runtime = _runtime(team)
    members = tuple(member.id for member in team.members)
    acted: list[str] = []
    step = 0
    while (scheduled := runtime.next_turn()) is not None:
        # One call per step; the chosen actor is in the enabled set, and a
        # multi-element set is resolved by declared order only (ruling D2).
        assert len(resolved) == step + 1
        enabled = resolved[-1]
        assert scheduled.actor.id in enabled
        assert scheduled.actor.id == next(actor for actor in (LEAD, *members) if actor in enabled)
        acted.append(scheduled.actor.id)
        runtime.record_message(
            scheduled_turn=scheduled, content=_content_for(team, scheduled.actor.id, step)
        )
        step += 1
    assert resolved[-1] == frozenset()
    assert is_complete(team.protocol, members, runtime.facts)
    if _autonomous(team):
        assert acted == [LEAD, WRITER, LEAD]
    else:
        assert acted == list(members)


@pytest.mark.parametrize("team", EXECUTED_RECIPES)
def test_runtime_schedules_nobody_when_protocol_semantics_enables_nobody(
    team: TeamSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collaboration_runtime, "enabled_slots", lambda *_: frozenset())
    assert _runtime(team).next_turn() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("team", EXECUTED_RECIPES)
async def test_control_completes_every_recipe_only_on_protocol_semantics_verdict(
    team: TeamSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = await load_historical_hub(team=team)
    members = tuple(member.id for member in team.members)
    if _autonomous(team):
        await act(hub, 0, LEAD, assign(WRITER))
        await act(hub, 1, WRITER, _content_for(team, WRITER, 1))
        await act(hub, 2, LEAD, conclude("done"))
    else:
        for index, member in enumerate(members):
            await act(hub, index, member, _content_for(team, member, index))
    interaction = await hub.interaction()
    assert is_complete(team.protocol, members, protocol_facts(interaction))
    outcome = team_typed_outcome(team, protocol_facts(interaction))
    kwargs: dict[str, Any] = {
        "interaction_id": hub.interaction_id,
        "execution_id": hub.parent_id,
        "coordinator": outcome if _autonomous(team) else None,
    }

    # Same facts, protocol says "not complete": Control refuses, zero writes.
    before = await hub.snapshot()
    monkeypatch.setattr(session_durable_interactions, "is_complete", lambda *_: False)
    with pytest.raises(RuntimeError, match="cannot complete"):
        await hub.control.commit_interaction_result(hub.session_id, **kwargs)
    assert await hub.snapshot() == before

    monkeypatch.undo()
    completed = await hub.control.commit_interaction_result(hub.session_id, **kwargs)
    assert completed.status is InteractionStatus.COMPLETED


def _first_actor(team: TeamSpec) -> str:
    return LEAD if _autonomous(team) else MEMBERS[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("team", EXECUTED_RECIPES)
async def test_control_admits_nobody_under_any_recipe_when_protocol_semantics_enables_nobody(
    team: TeamSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    # WP4d (G-03): every executed recipe — declared BROADCAST / PIPELINE as
    # much as the autonomous hub — is protocol-gated at admission: with mas
    # enabling nobody, not even the legitimate first actor can claim turn 0.
    hub = await load_historical_hub(team=team)
    first = _first_actor(team)
    before = await hub.snapshot()
    if _autonomous(team):
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(hub, 0, first)
        assert await hub.snapshot() == before
        return
    monkeypatch.setattr(session_durable_interactions, "enabled_slots", lambda *_: frozenset())
    with pytest.raises(RuntimeError, match="child execution admission conflict"):
        await admit(hub, 0, first)
    assert await hub.snapshot() == before
    monkeypatch.undo()
    admitted = await admit(hub, 0, first)
    assert admitted.agent_id == first


@pytest.mark.asyncio
@pytest.mark.parametrize("team", EXECUTED_RECIPES)
async def test_control_admission_asks_protocol_semantics_once_for_every_recipe(
    team: TeamSpec, monkeypatch: pytest.MonkeyPatch
) -> None:
    # WP4d (G-03): ``admit_durable_child_execution`` reaches enablement ONLY
    # through ``enabled_slots`` — one call over the admitted protocol and the
    # declared roster, before any effect, for declared recipes as for the hub.
    calls: list[tuple[Any, Any, Any]] = []
    original = session_durable_interactions.enabled_slots

    def recording(protocol: Any, members: Any, facts: Any) -> frozenset[str]:
        calls.append((protocol, members, facts))
        return original(protocol, members, facts)

    monkeypatch.setattr(session_durable_interactions, "enabled_slots", recording)
    hub = await load_historical_hub(team=team)
    first = _first_actor(team)
    if _autonomous(team):
        before = await hub.snapshot()
        with pytest.raises(WorkflowAdmissionError, match="autonomous TEAM execution is retired"):
            await admit(hub, 0, first)
        assert await hub.snapshot() == before
        assert calls == []
        return
    await admit(hub, 0, first)
    assert [(protocol, members) for protocol, members, _ in calls] == [(team.protocol, MEMBERS)]
    assert calls[0][2] == ProtocolFacts()


def test_enabled_sets_are_multi_element_for_declared_recipes_and_singleton_for_pipeline() -> None:
    # Ruling D2: BROADCAST enables every member that has not acted;
    # PIPELINE enables exactly the first such member in declared order.
    empty = ProtocolFacts()
    assert enabled_slots(_recipe("broadcast").protocol, MEMBERS, empty) == frozenset(MEMBERS)
    assert enabled_slots(_recipe("pipeline").protocol, MEMBERS, empty) == frozenset({MEMBERS[0]})
    assert enabled_slots(_recipe("autonomous").protocol, MEMBERS, empty) == frozenset({LEAD})
