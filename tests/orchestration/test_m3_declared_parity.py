"""M3-DECLARED parity tests (Y1-Y5 / P21-P25): pure DAG replacement for declared TEAM."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from hydramind.cli_parser import build_parser
from hydramind.cli_runtime import handle_run
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    DecisionRefusedError,
    EffectiveExecutionProfile,
    GoalWorkflowProposal,
    InMemorySessionStore,
    NodeStatus,
    OrchestratorDecision,
    OrchestratorDecisionTrigger,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    SessionTransitionProposal,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    WorkflowRevision,
)
from hydramind.control.workflow_contract import (
    WorkflowAdmissionError,
    declared_result_nodes,
    validate_workflow_blueprint,
    workflow_blueprint_digest,
)
from hydramind.harness.base import (
    InvocationResult,
    Message,
    ModelHint,
    StopReason,
    ToolCall,
    ToolSpec,
)
from hydramind.harness.provider import ModelProvider, ProviderRuntimeKind
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.orchestration.agent import OrchestratorAgent
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    ExecutionHarnessDependencies,
    default_execution_harness_factory,
)
from hydramind.orchestration.node_episode import default_report_builder
from hydramind.orchestration.planning_contracts import (
    GoalSpec,
    PlanRecipeInstance,
    PlanTaskSpec,
    validate_goal_workflow_proposal,
)
from hydramind.orchestration.recipe_planning import (
    expand_recipe_instances,
    recipe_membership,
    validate_recipe_expansion,
    validate_recipe_sources,
)
from hydramind.runtime import build_runtime_bundle, load_workflow_blueprint, run_workflow_file
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import verifier_gate_fn


@dataclass
class _RecordedCall:
    role: str | None
    system: str | None
    messages: tuple[Message, ...]
    tool_names: tuple[str, ...]


class _RecordingProvider(ModelProvider):
    """Controlled provider recording exact prompt/tool inputs per model call."""

    name = "recording-declared-provider"
    runtime_kind = ProviderRuntimeKind.UNKNOWN

    def __init__(self, turns: list[ScriptedTurn]) -> None:
        self._turns = list(turns)
        self.calls: list[_RecordedCall] = []

    def resolve_model(
        self,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
    ) -> str:
        return f"mock-{role or 'default'}-{model_hint.value}"

    def context_limit(self, role: str | None = None) -> int:
        del role
        return 64_000

    async def complete(
        self,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        system: str | None = None,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
        max_tokens: int | None = None,
    ) -> InvocationResult:
        del max_tokens
        self.calls.append(
            _RecordedCall(
                role=role,
                system=system,
                messages=tuple(messages),
                tool_names=tuple(tool.name for tool in (tools or ())),
            )
        )
        if not self._turns:
            raise AssertionError(f"unexpected model call #{len(self.calls)} for role={role!r}")
        turn = self._turns.pop(0)
        return InvocationResult(
            content=turn.content,
            tool_calls=turn.tool_calls,
            stop_reason=turn.stop_reason,
            model_id=self.resolve_model(role, model_hint),
            provider_id=self.name,
        )


def _pipeline_yaml(*, result_nodes: list[str] | None = None, include_mas_agent: bool = True) -> str:
    header = "name: m3_declared_brief_pipeline\nversion: '1'\n"
    if result_nodes is not None:
        items = "\n".join(f"  - {key}" for key in result_nodes)
        header += f"result_nodes:\n{items}\n"
    if not include_mas_agent:
        return (
            header
            + """
nodes:
  - key: researcher
    role: researcher
    description: Gather findings for the declared brief.
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      task_contract:
        objective: Deliver research findings for the supplied topic.
        acceptance_criteria: []
        expected_artifacts: []
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
  - key: analyst
    role: analyst
    description: Distill committed findings into prioritized insights.
    requires: [researcher]
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      task_contract:
        objective: Deliver prioritized insights grounded in research.
        acceptance_criteria: []
        expected_artifacts: []
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
  - key: writer
    role: writer
    description: Produce the verified brief using all committed ancestor outputs.
    requires: [analyst]
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      task_contract:
        objective: Produce a verified one-page brief artifact.
        acceptance_criteria: []
        expected_artifacts: [brief.md]
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
""".lstrip()
        )
    return (
        header
        + """
nodes:
  - key: researcher
    role: researcher
    description: Gather findings for the declared brief.
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      mas_agent:
        id: brief-researcher
        role: researcher
        instructions: Gather concrete factual findings for the brief.
        tools: [artifact.write_text]
      task_contract:
        objective: Deliver research findings for the supplied topic.
        acceptance_criteria: []
        expected_artifacts: []
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
  - key: analyst
    role: analyst
    description: Distill committed findings into prioritized insights.
    requires: [researcher]
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      mas_agent:
        id: brief-analyst
        role: analyst
        instructions: Distill research findings into three prioritized insights.
        tools: [artifact.write_text]
      task_contract:
        objective: Deliver prioritized insights grounded in research.
        acceptance_criteria: []
        expected_artifacts: []
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
  - key: writer
    role: writer
    description: Produce the verified brief using all committed ancestor outputs.
    requires: [analyst]
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      mas_agent:
        id: brief-writer
        role: writer
        instructions: Write brief.md via artifact.write_text using all prior outputs.
        tools: [artifact.write_text]
      task_contract:
        objective: Produce a verified one-page brief artifact.
        acceptance_criteria: []
        expected_artifacts: [brief.md]
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
""".lstrip()
    )


def _prompts_yaml() -> str:
    return """
researcher:
  system: Role template system for researcher.
  user_template: "Topic: {topic}\\nUpstream: {context}"
analyst:
  system: Role template system for analyst.
  user_template: "Topic: {topic}\\nUpstream: {context}"
writer:
  system: Role template system for writer.
  user_template: "Topic: {topic}\\nUpstream: {context}"
""".lstrip()


def _write_brief_turns(
    *,
    researcher_text: str,
    analyst_text: str,
    brief_content: str,
    writer_final: str,
) -> list[ScriptedTurn]:
    return [
        ScriptedTurn(content=researcher_text),
        ScriptedTurn(content=analyst_text),
        ScriptedTurn(
            content="Writing brief.md now.",
            tool_calls=(
                ToolCall(
                    id="call-write-brief",
                    name="artifact.write_text",
                    arguments={"path": "brief.md", "content": brief_content},
                ),
            ),
            stop_reason=StopReason.TOOL_USE,
        ),
        ScriptedTurn(content=writer_final),
    ]


# ---- Y1: result_nodes admission, digest, completion, and negative cases ----


@pytest.mark.asyncio
async def test_m3_declared_result_selection_is_admitted_and_not_routing(tmp_path: Path) -> None:
    """P23/P25: result_nodes selects summary_output without skipping work or routing."""

    default_path = tmp_path / "default.yaml"
    selected_path = tmp_path / "selected.yaml"
    non_sink_path = tmp_path / "non_sink.yaml"
    default_path.write_text(_pipeline_yaml(result_nodes=None), encoding="utf-8")
    selected_path.write_text(
        _pipeline_yaml(result_nodes=["researcher", "analyst", "writer"]),
        encoding="utf-8",
    )
    non_sink_path.write_text(_pipeline_yaml(result_nodes=["researcher"]), encoding="utf-8")

    default_bp = load_workflow_blueprint(default_path)
    selected_bp = load_workflow_blueprint(selected_path)
    non_sink_bp = load_workflow_blueprint(non_sink_path)

    assert default_bp.result_nodes is None
    assert declared_result_nodes(default_bp) == ("writer",)
    assert OrchestratorAgent.declared_result_nodes(default_bp) == ("writer",)
    assert selected_bp.result_nodes == ("researcher", "analyst", "writer")
    assert OrchestratorAgent.declared_result_nodes(selected_bp) == (
        "researcher",
        "analyst",
        "writer",
    )
    assert workflow_blueprint_digest(default_bp) != workflow_blueprint_digest(selected_bp)
    assert workflow_blueprint_digest(selected_bp) != workflow_blueprint_digest(non_sink_bp)

    # Selecting a non-sink node STILL executes analyst and writer (including brief.md proof).
    artifact_root = tmp_path / "artifacts-nonsink"
    provider = _RecordingProvider(
        _write_brief_turns(
            researcher_text="Research findings alpha",
            analyst_text="Analyst insights beta",
            brief_content="# Brief\nNon-sink selection still builds writer artifact.\n",
            writer_final="Writer finished brief.md.",
        )
    )
    session = await run_workflow_file(
        non_sink_path,
        input_payload={"topic": "non-sink-check"},
        provider=provider,
        env_file=None,
        artifact_root=artifact_root,
    )
    assert session.status is SessionStatus.COMPLETED
    assert list(session.summary_output.keys()) == ["researcher"]
    assert session.summary_output["researcher"]["text"] == "Research findings alpha"
    assert session.nodes["analyst"].status is NodeStatus.COMPLETED
    assert session.nodes["writer"].status is NodeStatus.COMPLETED
    assert (artifact_root / "brief.md").exists()
    assert session.runtime_format == "node-execution-1"

    # A legal DECLARED workflow revision changing only result_nodes updates digest
    # and completion output without rerunning or rebinding completed nodes.
    db_path = tmp_path / "revise-selector.sqlite"
    store = SqliteSessionStore(db_path)
    service = SessionService(store)
    created = await service.create_session(default_bp, orchestration=SessionOrchestration.DECLARED)
    old_assignments = {key: node.assignment_id for key, node in created.nodes.items()}
    revised = await service.apply_workflow_revision(
        created.id,
        WorkflowRevision(
            expected_base_digest=created.workflow_digest,
            revised_blueprint=selected_bp,
            reason="expose all pipeline leaf results",
        ),
    )
    reloaded = await SqliteSessionStore(db_path).get(created.id)
    assert reloaded is not None
    assert reloaded.workflow_blueprint.result_nodes == ("researcher", "analyst", "writer")
    assert reloaded.workflow_digest == workflow_blueprint_digest(selected_bp)
    assert {key: node.assignment_id for key, node in reloaded.nodes.items()} == old_assignments
    assert revised.version == created.version + 1
    assert revised.workflow_digest == workflow_blueprint_digest(selected_bp)
    assert revised.workflow_digest != created.workflow_digest

    # Non-sink selection STILL fails closed when writer omits brief.md (never skips Gate).
    missing_nonsink_root = tmp_path / "artifacts-nonsink-missing"
    waiting = await run_workflow_file(
        non_sink_path,
        input_payload={"topic": "non-sink-missing-artifact"},
        provider=_RecordingProvider(
            [
                ScriptedTurn(content="R-only"),
                ScriptedTurn(content="A-only"),
                ScriptedTurn(content="Forgot to write brief.md"),
            ]
        ),
        env_file=None,
        artifact_root=missing_nonsink_root,
    )
    assert waiting.status is SessionStatus.WAITING_GATE
    assert waiting.nodes["writer"].status is NodeStatus.PENDING_GATE
    assert waiting.summary_output == {}

    # DECLARED apply_workflow_revision with invalid result_nodes (empty, unknown, duplicate,
    # or removing a node still named in result_nodes) refuses with zero writes.
    before_bad_rev = (await SqliteSessionStore(db_path).get(created.id))
    assert before_bad_rev is not None
    before_snapshot = before_bad_rev.model_dump(mode="json")
    for bad_bp, match in (
        (selected_bp.model_copy(update={"result_nodes": ()}), "must not be empty"),
        (selected_bp.model_copy(update={"result_nodes": ("ghost",)}), "unknown node"),
        (selected_bp.model_copy(update={"result_nodes": ("writer", "writer")}), "duplicate"),
        (
            selected_bp.model_copy(
                update={
                    "nodes": selected_bp.nodes[:2],
                    "result_nodes": ("researcher", "analyst", "writer"),
                }
            ),
            "unknown node",
        ),
    ):
        with pytest.raises(WorkflowAdmissionError, match=match):
            await service.apply_workflow_revision(
                created.id,
                WorkflowRevision(
                    expected_base_digest=before_bad_rev.workflow_digest,
                    revised_blueprint=bad_bp,
                    reason="invalid selector revision",
                ),
            )
    after_bad_rev = await SqliteSessionStore(db_path).get(created.id)
    assert after_bad_rev is not None
    assert after_bad_rev.model_dump(mode="json") == before_snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("nodes", "result_nodes", "match"),
    [
        (
            (WorkflowNodeSpec(key="a", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY),),
            (),
            "must not be empty",
        ),
        ((), ("a",), "empty workflow cannot declare result_nodes"),
        (
            (WorkflowNodeSpec(key="a", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY),),
            ("a", "a"),
            "duplicate",
        ),
        (
            (WorkflowNodeSpec(key="a", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY),),
            ("ghost",),
            "unknown node",
        ),
        (
            (WorkflowNodeSpec(key="a", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY),),
            ("   ",),
            "must not be empty",
        ),
    ],
    ids=["empty-nonempty-graph", "nonempty-empty-graph", "duplicate", "unknown", "whitespace"],
)
async def test_m3_declared_result_selection_refuses_invalid_with_zero_writes(
    nodes: tuple[WorkflowNodeSpec, ...],
    result_nodes: tuple[str, ...],
    match: str,
) -> None:
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _proposal: None)
    blueprint = WorkflowBlueprint(name="bad-selector", nodes=nodes, result_nodes=result_nodes)

    with pytest.raises(WorkflowAdmissionError, match=match):
        await service.create_session(blueprint, orchestration=SessionOrchestration.DECLARED)
    assert await store.all_ids() == []


@pytest.mark.asyncio
async def test_m3_result_nodes_rejected_for_autonomous_recipes_and_mismatched_completion() -> None:
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _proposal: None)
    node_a = WorkflowNodeSpec(
        key="a",
        role="researcher",
        gate_policy=BUILTIN_NO_GATE_POLICY,
        config={"execution_mode": "subagent", "tools": []},
    )
    node_b = WorkflowNodeSpec(
        key="b",
        role="writer",
        requires=("a",),
        gate_policy=BUILTIN_NO_GATE_POLICY,
        config={"execution_mode": "subagent", "tools": []},
    )
    bp_with_selector = WorkflowBlueprint(
        name="selected",
        nodes=(node_a, node_b),
        result_nodes=("a", "b"),
    )

    # 1. Recipe sources MUST NOT declare result_nodes (source validation & direct expansion/check).
    bad_recipe_goal = GoalSpec(objective="goal", recipes=(bp_with_selector,))
    with pytest.raises(WorkflowAdmissionError, match="recipe sources must not declare result_nodes"):
        validate_recipe_sources(bad_recipe_goal)
    with pytest.raises(WorkflowAdmissionError, match="recipe sources must not declare result_nodes"):
        expand_recipe_instances(
            bad_recipe_goal,
            (PlanRecipeInstance(recipe_name="selected", instance_id="r1"),),
        )
    binding = recipe_membership(bp_with_selector, "r1")
    expanded_for_check = WorkflowBlueprint(
        name="goal",
        nodes=(
            node_a.model_copy(update={"key": "r1/a", "requires": ()}),
            node_b.model_copy(update={"key": "r1/b", "requires": ("r1/a",)}),
        ),
    )
    with pytest.raises(WorkflowAdmissionError, match="recipe sources must not declare result_nodes"):
        validate_recipe_expansion(bad_recipe_goal, expanded_for_check, (binding,))

    # 2. AUTONOMOUS workflow admission (both direct helper and Control create/revise) MUST reject
    #    result_nodes with zero writes.
    goal_dict = GoalSpec(objective="goal").model_dump(mode="json")
    proposal = GoalWorkflowProposal(
        goal=goal_dict,
        blueprint=bp_with_selector,
        plan_annotations={"rationale": "bad"},
    )
    with pytest.raises(WorkflowAdmissionError, match="autonomous workflow blueprints must not"):
        validate_goal_workflow_proposal(proposal)

    profile = EffectiveExecutionProfile(
        external_prompt_identity="sha256:" + "0" * 64,
        max_decision_rounds=3,
        decision_rounds_threshold=1,
    )
    with pytest.raises(WorkflowAdmissionError, match="autonomous workflow blueprints must not"):
        await service.create_goal_session(
            proposal,
            orchestration=SessionOrchestration.AUTONOMOUS,
            effective_execution_profile=profile,
        )
    assert await store.all_ids() == []

    # Autonomous revision via commit_orchestrator_decision MUST refuse result_nodes with zero writes.
    auto_service = SessionService(
        InMemorySessionStore(),
        goal_workflow_admission=validate_goal_workflow_proposal,
    )
    valid_auto_bp = WorkflowBlueprint(name="auto-ok", nodes=(node_a, node_b))
    auto_session = await auto_service.create_goal_session(
        GoalWorkflowProposal(
            goal=goal_dict,
            blueprint=valid_auto_bp,
            plan_annotations={"rationale": "initial"},
        ),
        orchestration=SessionOrchestration.AUTONOMOUS,
        effective_execution_profile=profile,
    )
    await auto_service.mark_session_running(auto_session.id)
    reserved = await auto_service.reserve_decision_round(auto_session.id)
    before_auto_rev = reserved.model_dump(mode="json")
    bad_revision_proposal = GoalWorkflowProposal(
        goal=goal_dict,
        blueprint=valid_auto_bp.model_copy(update={"result_nodes": ("a", "b")}),
        plan_annotations={"rationale": "illegal result_nodes"},
    )
    with pytest.raises(DecisionRefusedError, match="autonomous workflow blueprints must not"):
        await auto_service.commit_orchestrator_decision(
            auto_session.id,
            OrchestratorDecision(
                round=reserved.decision_rounds_used,
                trigger=OrchestratorDecisionTrigger.READY_SET_EMPTY,
                expected_base_digest=reserved.workflow_digest,
                delta_digest="sha256:" + "1" * 64,
                revision=bad_revision_proposal,
            ),
        )
    after_auto_rev = (await auto_service.get_session(auto_session.id)).model_dump(mode="json")
    assert after_auto_rev == before_auto_rev

    # 3. Direct Control completion proposal on a DECLARED session MUST match admitted result_nodes.
    gate_fn = verifier_gate_fn()
    control = ControlPlane(service, gate_fn=gate_fn)
    provider = _RecordingProvider(
        [ScriptedTurn(content="output-a"), ScriptedTurn(content="output-b")]
    )
    agent = OrchestratorAgent(provider=provider, control=control, workflow=bp_with_selector)
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    finished = await service.get_session(session.id)
    assert finished.status is SessionStatus.COMPLETED
    assert tuple(finished.summary_output.keys()) == ("a", "b")

    # Now test mismatched completion proposal directly on a RUNNING session with both nodes done.
    session2 = await service.create_session(
        bp_with_selector, orchestration=SessionOrchestration.DECLARED
    )

    class _StopBeforeCompleteControl(ControlPlane):
        async def consume_session_transition_proposal(
            self, sid: str, prop: SessionTransitionProposal
        ):  # type: ignore[override]
            raise RuntimeError("intercept-completion")

    stop_agent = OrchestratorAgent(
        provider=_RecordingProvider([ScriptedTurn(content="a2"), ScriptedTurn(content="b2")]),
        control=_StopBeforeCompleteControl(service, gate_fn=gate_fn),
        workflow=bp_with_selector,
    )
    with pytest.raises(RuntimeError, match="intercept-completion"):
        await stop_agent.run_session(session2.id)

    before = (await service.get_session(session2.id)).model_dump(mode="json")
    ready_session = await service.get_session(session2.id)
    for bad_results in (("b",), ("b", "a"), ("a",)):
        bad_proposal = OrchestratorAgent.session_completion_proposal(ready_session, bad_results)
        with pytest.raises(DecisionRefusedError, match="declared completion result_nodes"):
            await control.consume_session_transition_proposal(session2.id, bad_proposal)
    after = (await service.get_session(session2.id)).model_dump(mode="json")
    assert after == before
    assert ready_session.status is SessionStatus.RUNNING


def test_load_workflow_blueprint_parses_and_validates_result_nodes_types(tmp_path: Path) -> None:
    scalar = tmp_path / "scalar.yaml"
    scalar.write_text(
        "name: bad\nresult_nodes: writer\nnodes:\n  - key: writer\n    role: writer\n",
        encoding="utf-8",
    )
    with pytest.raises(TypeError, match="result_nodes must be a list"):
        load_workflow_blueprint(scalar)

    non_str = tmp_path / "non_str.yaml"
    non_str.write_text(
        "name: bad\nresult_nodes: [123]\nnodes:\n  - key: writer\n    role: writer\n",
        encoding="utf-8",
    )
    with pytest.raises(TypeError, match="must be a string"):
        load_workflow_blueprint(non_str)

    empty_list = tmp_path / "empty_list.yaml"
    empty_list.write_text(
        "name: bad\nresult_nodes: []\nnodes:\n  - key: writer\n    role: writer\n",
        encoding="utf-8",
    )
    loaded_empty = load_workflow_blueprint(empty_list)
    assert loaded_empty.result_nodes == ()
    with pytest.raises(WorkflowAdmissionError, match="must not be empty"):
        validate_workflow_blueprint(loaded_empty)


# ---- Y2: YAML explicit empty tools: [] preservation & zero-tool recipes ----


def test_load_workflow_blueprint_preserves_explicit_empty_tools_for_recipes(
    tmp_path: Path,
) -> None:
    yaml_path = tmp_path / "zero_tools_recipe.yaml"
    yaml_path.write_text(
        """
name: zero_tools_recipe
version: "1"
nodes:
  - key: researcher
    role: researcher
    tools: []
    config:
      execution_mode: subagent
      task_contract:
        objective: Gather findings without tools.
        acceptance_criteria: []
        expected_artifacts: []
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
  - key: analyst
    role: analyst
    requires: [researcher]
    config:
      execution_mode: subagent
      tools: []
      task_contract:
        objective: Synthesize findings without tools.
        acceptance_criteria: []
        expected_artifacts: []
        negative_cases: []
        verifier_refs: []
        metadata: {}
        quality_contract: null
  - key: omitted
    role: writer
    requires: [analyst]
    config:
      execution_mode: subagent
""".lstrip(),
        encoding="utf-8",
    )
    loaded = load_workflow_blueprint(yaml_path)
    assert loaded.nodes[0].config["tools"] == []
    assert loaded.nodes[1].config["tools"] == []
    assert "tools" not in loaded.nodes[2].config

    # Recipe source with explicit tools: [] passes PlanTaskSpec and pure expansion.
    recipe_bp = WorkflowBlueprint(
        name="zero_tools_recipe",
        version="1",
        nodes=loaded.nodes[:2],
    )
    goal = GoalSpec(objective="Analyze topic", available_tools=(), recipes=(recipe_bp,))
    validate_recipe_sources(goal)
    expanded_tasks, bindings = expand_recipe_instances(
        goal,
        (PlanRecipeInstance(recipe_name="zero_tools_recipe", instance_id="run1"),),
    )
    expanded_bp = WorkflowBlueprint(
        name="goal",
        nodes=tuple(task.to_workflow_node() for task in expanded_tasks),
    )
    handwritten_bp = WorkflowBlueprint(
        name="goal",
        nodes=(
            recipe_bp.nodes[0].model_copy(update={"key": "run1/researcher", "requires": ()}),
            recipe_bp.nodes[1].model_copy(
                update={"key": "run1/analyst", "requires": ("run1/researcher",)}
            ),
        ),
    )
    assert expanded_bp == handwritten_bp
    assert workflow_blueprint_digest(expanded_bp) == workflow_blueprint_digest(handwritten_bp)
    validate_recipe_expansion(goal, expanded_bp, bindings)
    assert PlanTaskSpec.from_workflow_node(loaded.nodes[0]).tools == ()
    # Omitted tools node MUST still be rejected by PlanTaskSpec (no implicit tools default).
    with pytest.raises(WorkflowAdmissionError, match="missing tools"):
        PlanTaskSpec.from_workflow_node(loaded.nodes[2])


def test_load_workflow_blueprint_rejects_invalid_tools_and_preserves_null_omission(
    tmp_path: Path,
) -> None:
    """Y2 negative cases: invalid types, empty/whitespace entries, null omission, dual decl, dups."""

    for name, body, exc_type, match in (
        (
            "scalar.yaml",
            "name: bad\nnodes:\n  - key: a\n    role: writer\n    tools: foo\n",
            TypeError,
            "must be a list of tool names",
        ),
        (
            "non_str.yaml",
            "name: bad\nnodes:\n  - key: a\n    role: writer\n    tools: [123]\n",
            TypeError,
            "must be a tool name string",
        ),
        (
            "empty_str.yaml",
            'name: bad\nnodes:\n  - key: a\n    role: writer\n    tools: [""]\n',
            ValueError,
            "must not be empty",
        ),
        (
            "whitespace_str.yaml",
            'name: bad\nnodes:\n  - key: a\n    role: writer\n    tools: ["   "]\n',
            ValueError,
            "must not be empty",
        ),
        (
            "dual_empty.yaml",
            "name: bad\nnodes:\n  - key: a\n    role: writer\n    tools: []\n    config:\n      tools: []\n",
            ValueError,
            "both typed and config",
        ),
    ):
        bad_path = tmp_path / name
        bad_path.write_text(body, encoding="utf-8")
        with pytest.raises(exc_type, match=match):
            load_workflow_blueprint(bad_path)

    null_path = tmp_path / "null_tools.yaml"
    null_path.write_text(
        """
name: null_tools
nodes:
  - key: top_null
    role: writer
    tools: null
  - key: cfg_null
    role: writer
    config:
      tools: null
""".lstrip(),
        encoding="utf-8",
    )
    loaded_null = load_workflow_blueprint(null_path)
    assert "tools" not in loaded_null.nodes[0].config
    assert "tools" not in loaded_null.nodes[1].config
    with pytest.raises(WorkflowAdmissionError, match="missing tools"):
        PlanTaskSpec.from_workflow_node(loaded_null.nodes[0])

    # Duplicate tools at Control blueprint validation fail closed.
    dup_bp = WorkflowBlueprint(
        name="dup_tools",
        nodes=(
            WorkflowNodeSpec(
                key="a",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"tools": ["artifact.write_text", "artifact.write_text"]},
            ),
        ),
    )
    with pytest.raises(WorkflowAdmissionError, match="duplicate"):
        validate_workflow_blueprint(dup_bp)


# ---- Y3: P21 PIPELINE visibility, same-role instructions/tools, P22 BROADCAST isolation ----


@pytest.mark.asyncio
async def test_m3_pipeline_chain_exposes_all_committed_ancestors(tmp_path: Path) -> None:
    """P21: writer reads FULL committed researcher and analyst outputs; zero main calls."""

    workflow_path = tmp_path / "workflow.yaml"
    prompts_path = tmp_path / "prompts.yaml"
    workflow_path.write_text(
        _pipeline_yaml(result_nodes=["researcher", "analyst", "writer"]),
        encoding="utf-8",
    )
    prompts_path.write_text(_prompts_yaml(), encoding="utf-8")

    # >512 chars to prove full committed output is threaded, never a truncated preview.
    long_research = "RESEARCH-MARKER-ALPHA::" + ("facts-" * 110) + "::END-RESEARCH"
    long_analysis = "ANALYSIS-MARKER-BETA::" + ("insights-" * 80) + "::END-ANALYSIS"
    brief_body = "# Architecture Brief\nGrounded in full committed researcher + analyst facts.\n"

    provider = _RecordingProvider(
        _write_brief_turns(
            researcher_text=long_research,
            analyst_text=long_analysis,
            brief_content=brief_body,
            writer_final="Brief written to brief.md.",
        )
    )
    artifact_root = tmp_path / "artifacts"
    session = await run_workflow_file(
        workflow_path,
        input_payload={"topic": "HydraMind M3"},
        provider=provider,
        env_file=None,
        artifact_root=artifact_root,
    )

    assert session.status is SessionStatus.COMPLETED
    assert session.runtime_format == "node-execution-1"
    assert [call.role for call in provider.calls] == ["researcher", "analyst", "writer", "writer"]

    # mas_agent.instructions override role template system prompts.
    assert provider.calls[0].system == "Gather concrete factual findings for the brief."
    assert provider.calls[1].system == "Distill research findings into three prioritized insights."
    assert provider.calls[2].system == "Write brief.md via artifact.write_text using all prior outputs."

    # Analyst sees researcher; writer sees BOTH researcher and analyst in full.
    analyst_prompt = provider.calls[1].messages[0].content
    writer_prompt = provider.calls[2].messages[0].content
    assert long_research in analyst_prompt
    assert long_research in writer_prompt
    assert long_analysis in writer_prompt
    assert "END-RESEARCH" in writer_prompt
    assert "END-ANALYSIS" in writer_prompt

    assert list(session.summary_output.keys()) == ["researcher", "analyst", "writer"]
    assert session.summary_output["researcher"]["text"] == long_research
    assert session.summary_output["analyst"]["text"] == long_analysis
    assert session.summary_output["writer"]["text"] == "Brief written to brief.md."
    assert "collaboration" not in session.summary_output["writer"]
    assert (artifact_root / "brief.md").read_text(encoding="utf-8") == brief_body


@pytest.mark.asyncio
async def test_m3_same_role_members_preserve_distinct_instructions_actor_and_tools(
    tmp_path: Path,
) -> None:
    """Three leaves sharing model role 'writer' keep separate actor, instructions/fallback, and tools."""

    workflow_path = tmp_path / "shared_role.yaml"
    prompts_path = tmp_path / "prompts.yaml"
    prompts_path.write_text(
        """
writer:
  system: Role template system for writer.
  user_template: "Write output for {node_key}"
""".lstrip(),
        encoding="utf-8",
    )
    workflow_path.write_text(
        """
name: m3_shared_role_members
version: "1"
result_nodes: [first_writer, second_writer, third_writer]
nodes:
  - key: first_writer
    role: writer
    tools: [artifact.write_text, time.now]
    config:
      execution_mode: subagent
      mas_agent:
        id: first-writer
        role: writer
        instructions: "Literal {not_a_template}: write brief-a.md with artifact.write_text."
        tools: [artifact.write_text]
      task_contract:
        objective: Produce brief-a.md.
        expected_artifacts: [brief-a.md]
  - key: second_writer
    role: writer
    tools: [artifact.write_text, time.now]
    config:
      execution_mode: subagent
      mas_agent:
        id: second-writer
        role: writer
        instructions: "Second distinct writer: write brief-b.md and may check time.now."
        tools: [artifact.write_text, time.now]
      task_contract:
        objective: Produce brief-b.md.
        expected_artifacts: [brief-b.md]
  - key: third_writer
    role: writer
    tools: [artifact.write_text]
    config:
      execution_mode: subagent
      mas_agent:
        id: third-writer
        role: writer
        instructions: ""
        tools: []
      task_contract:
        objective: Produce third note using role template system fallback.
        expected_artifacts: []
""".lstrip(),
        encoding="utf-8",
    )
    provider = _RecordingProvider(
        [
            ScriptedTurn(
                content="writing a",
                tool_calls=(
                    ToolCall(
                        id="c-a",
                        name="artifact.write_text",
                        arguments={"path": "brief-a.md", "content": "Brief A"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content="Done A"),
            ScriptedTurn(
                content="writing b",
                tool_calls=(
                    ToolCall(
                        id="c-b",
                        name="artifact.write_text",
                        arguments={"path": "brief-b.md", "content": "Brief B"},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content="Done B"),
            ScriptedTurn(content="Done C"),
        ]
    )
    artifact_root = tmp_path / "artifacts"
    observer = ListObserver()
    emitter = Emitter(observers=[observer])
    captured_requests: list[ExecutionEpisodeRequest] = []

    def _capturing_harness_factory(deps: ExecutionHarnessDependencies) -> Any:
        inner = default_execution_harness_factory(deps)

        class _CapturingHarness:
            name = inner.name

            async def run_episode(self, request: ExecutionEpisodeRequest) -> Any:
                captured_requests.append(request)
                return await inner.run_episode(request)

        return _CapturingHarness()

    bundle = build_runtime_bundle(
        workflow_path,
        provider=provider,
        env_file=None,
        artifact_root=artifact_root,
        emitter=emitter,
        execution_harness_factory=_capturing_harness_factory,
    )
    started = await bundle.agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await bundle.agent.run_session(started.id)
    session = await bundle.service.get_session(started.id)

    assert session.status is SessionStatus.COMPLETED
    assert [call.role for call in provider.calls] == [
        "writer",
        "writer",
        "writer",
        "writer",
        "writer",
    ]
    assert [req.agent.id for req in captured_requests] == [
        "first-writer",
        "second-writer",
        "third-writer",
    ]
    started_actors = [
        event.actor
        for event in observer.events
        if event.kind is ObservationEventKind.AGENT_TURN_STARTED
    ]
    completed_actors = [
        event.actor
        for event in observer.events
        if event.kind is ObservationEventKind.AGENT_TURN_COMPLETED
    ]
    assert started_actors == ["first-writer", "second-writer", "third-writer"]
    assert completed_actors == ["first-writer", "second-writer", "third-writer"]
    assert provider.calls[0].system == "Literal {not_a_template}: write brief-a.md with artifact.write_text."
    assert provider.calls[0].tool_names == ("artifact.write_text",)
    assert provider.calls[2].system == "Second distinct writer: write brief-b.md and may check time.now."
    assert provider.calls[2].tool_names == ("artifact.write_text", "time.now")
    # Empty mas_agent.instructions falls back to the external role prompt template.
    assert provider.calls[4].system == "Role template system for writer."
    assert (artifact_root / "brief-a.md").read_text(encoding="utf-8") == "Brief A"
    assert (artifact_root / "brief-b.md").read_text(encoding="utf-8") == "Brief B"
    assert list(session.summary_output.keys()) == [
        "first_writer",
        "second_writer",
        "third_writer",
    ]


@pytest.mark.asyncio
async def test_m3_broadcast_peers_do_not_enter_each_others_prompt(tmp_path: Path) -> None:
    """P22: independent BROADCAST leaves never see sibling outputs, only explicit shared prep."""

    workflow_path = tmp_path / "broadcast.yaml"
    workflow_path.write_text(
        """
name: m3_declared_broadcast
version: "1"
nodes:
  - key: prep
    role: researcher
    tools: []
    config:
      execution_mode: subagent
  - key: alpha
    role: researcher
    requires: [prep]
    tools: []
    config:
      execution_mode: subagent
  - key: beta
    role: analyst
    requires: [prep]
    tools: []
    config:
      execution_mode: subagent
  - key: gamma
    role: writer
    requires: [prep]
    tools: []
    config:
      execution_mode: subagent
""".lstrip(),
        encoding="utf-8",
    )
    provider = _RecordingProvider(
        [
            ScriptedTurn(content="SHARED-PREP-DATA"),
            ScriptedTurn(content="ALPHA-SECRET-OUTPUT"),
            ScriptedTurn(content="BETA-SECRET-OUTPUT"),
            ScriptedTurn(content="GAMMA-SECRET-OUTPUT"),
        ]
    )
    session = await run_workflow_file(
        workflow_path,
        input_payload={"topic": "Broadcast isolation"},
        provider=provider,
        env_file=None,
    )

    assert session.status is SessionStatus.COMPLETED
    assert session.runtime_format == "node-execution-1"
    # Default sinks are the three broadcast leaves in blueprint order.
    assert list(session.summary_output.keys()) == ["alpha", "beta", "gamma"]
    alpha_msg = provider.calls[1].messages[0].content
    beta_msg = provider.calls[2].messages[0].content
    gamma_msg = provider.calls[3].messages[0].content
    for msg in (alpha_msg, beta_msg, gamma_msg):
        assert "SHARED-PREP-DATA" in msg
    assert "ALPHA-SECRET-OUTPUT" not in beta_msg
    assert "ALPHA-SECRET-OUTPUT" not in gamma_msg
    assert "BETA-SECRET-OUTPUT" not in gamma_msg


# ---- Y4: P23 per-leaf proof ownership & P24 recipe identity/protection ----


@pytest.mark.asyncio
async def test_m3_explicit_collect_and_leaf_contracts_replace_team_payload(tmp_path: Path) -> None:
    """P23: only writer owns brief.md proof; missing artifact suspends at R4 without completion."""

    workflow_path = tmp_path / "pipeline.yaml"
    workflow_path.write_text(
        _pipeline_yaml(result_nodes=["researcher", "analyst", "writer"]),
        encoding="utf-8",
    )
    artifact_root = tmp_path / "artifacts"

    # Positive: writer creates brief.md -> artifact.exists proof belongs strictly to writer.
    ok_session = await run_workflow_file(
        workflow_path,
        input_payload={"topic": "Proof ownership"},
        provider=_RecordingProvider(
            _write_brief_turns(
                researcher_text="R-ok",
                analyst_text="A-ok",
                brief_content="Verified content",
                writer_final="W-ok",
            )
        ),
        env_file=None,
        artifact_root=artifact_root,
    )
    assert ok_session.status is SessionStatus.COMPLETED
    for non_writer in ("researcher", "analyst"):
        attempt = ok_session.nodes[non_writer].latest_attempt()
        assert attempt is not None
        assert all(
            item.get("evaluator_ref") != "artifact.exists"
            for item in attempt.output.get("_verifier_results", ())
        )
    writer_attempt = ok_session.nodes["writer"].latest_attempt()
    assert writer_attempt is not None
    assert any(
        item.get("evaluator_ref") == "artifact.exists" and item.get("proof_status") == "proven"
        for item in writer_attempt.output.get("_verifier_results", ())
    )

    # Negative: writer claims done WITHOUT writing brief.md -> R4 AWAIT_GATE, no completion.
    missing_root = tmp_path / "artifacts-missing"
    failed_session = await run_workflow_file(
        workflow_path,
        input_payload={"topic": "Missing artifact"},
        provider=_RecordingProvider(
            [
                ScriptedTurn(content="R-ok"),
                ScriptedTurn(content="A-ok"),
                ScriptedTurn(content="I pretend I wrote brief.md."),
            ]
        ),
        env_file=None,
        artifact_root=missing_root,
    )
    assert failed_session.status is SessionStatus.WAITING_GATE
    assert failed_session.nodes["researcher"].status is NodeStatus.COMPLETED
    assert failed_session.nodes["analyst"].status is NodeStatus.COMPLETED
    assert failed_session.nodes["writer"].status is NodeStatus.PENDING_GATE
    assert failed_session.summary_output == {}


def test_m3_recipe_identity_digest_protection_and_external_edges_survive(tmp_path: Path) -> None:
    """P24: pure recipe YAML expansion equals hand-written DAG digest and keeps protection."""

    source_path = tmp_path / "recipe_source.yaml"
    source_path.write_text(
        _pipeline_yaml(result_nodes=None, include_mas_agent=False),
        encoding="utf-8",
    )
    source_bp = load_workflow_blueprint(source_path)

    goal = GoalSpec(
        objective="Produce brief via recipe",
        available_tools=("artifact.write_text",),
        recipes=(source_bp,),
    )
    validate_recipe_sources(goal)

    prep = WorkflowNodeSpec(
        key="prep",
        role="researcher",
        gate_policy=BUILTIN_NO_GATE_POLICY,
        config={"execution_mode": "subagent", "tools": ["artifact.write_text"]},
    )
    expanded_tasks, bindings = expand_recipe_instances(
        goal,
        (
            PlanRecipeInstance(
                recipe_name=source_bp.name,
                instance_id="brief",
                entry_requires={"researcher": ("prep",)},
            ),
        ),
    )
    expanded_bp = WorkflowBlueprint(
        name="autonomous_goal",
        nodes=(prep, *(task.to_workflow_node() for task in expanded_tasks)),
    )
    handwritten_bp = WorkflowBlueprint(
        name="autonomous_goal",
        nodes=(
            prep,
            source_bp.nodes[0].model_copy(update={"key": "brief/researcher", "requires": ("prep",)}),
            source_bp.nodes[1].model_copy(
                update={"key": "brief/analyst", "requires": ("brief/researcher",)}
            ),
            source_bp.nodes[2].model_copy(
                update={"key": "brief/writer", "requires": ("brief/analyst",)}
            ),
        ),
    )
    assert expanded_bp == handwritten_bp
    assert workflow_blueprint_digest(expanded_bp) == workflow_blueprint_digest(handwritten_bp)
    validate_recipe_expansion(goal, expanded_bp, bindings)

    # Tampering an internal recipe node fails admission.
    tampered_nodes = list(expanded_bp.nodes)
    tampered_nodes[2] = tampered_nodes[2].model_copy(update={"requires": ("prep",)})
    tampered_bp = expanded_bp.model_copy(update={"nodes": tuple(tampered_nodes)})
    with pytest.raises(WorkflowAdmissionError, match="recipe entry/exit binding"):
        validate_recipe_expansion(goal, tampered_bp, bindings)


# ---- Y5: P25 CLI end-to-end and SQLite crash/resume without replay ----


def _assert_writer_artifact_proven(session: Any) -> None:
    attempt = session.nodes["writer"].latest_attempt()
    assert attempt is not None
    assert any(
        item.get("evaluator_ref") == "artifact.exists" and item.get("proof_status") == "proven"
        for item in attempt.output.get("_verifier_results", ())
    )


@pytest.mark.asyncio
async def test_m3_declared_cli_example_and_resume_use_only_session_substrate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """P25: real CLI run + SQLite mid-DAG and post-receipt crash recovery with zero replay."""

    workflow_dir = tmp_path / "declared_brief"
    workflow_dir.mkdir()
    workflow_path = workflow_dir / "workflow.yaml"
    prompts_path = workflow_dir / "prompts.yaml"
    workflow_path.write_text(
        _pipeline_yaml(result_nodes=["researcher", "analyst", "writer"]),
        encoding="utf-8",
    )
    prompts_path.write_text(_prompts_yaml(), encoding="utf-8")

    # Record a deterministic 4-turn input-keyed fixture (including writer's post-tool reply).
    cli_artifacts = tmp_path / "cli-artifacts"
    brief_text = "# Declared Pure-DAG Brief\nDelivered via CLI without DurableInteraction.\n"
    recorder = MockProvider(
        scripted=[
            ScriptedTurn(content="CLI Researcher findings."),
            ScriptedTurn(content="CLI Analyst prioritized insights."),
            ScriptedTurn(
                content="CLI Writer persisting brief.md.",
                tool_calls=(
                    ToolCall(
                        id="cli-write",
                        name="artifact.write_text",
                        arguments={"path": "brief.md", "content": brief_text},
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content="CLI Writer finished brief.md."),
        ],
        record=True,
    )
    await run_workflow_file(
        workflow_path,
        input_payload={"topic": "CLI parity"},
        provider=recorder,
        env_file=None,
        artifact_root=cli_artifacts,
    )
    fixture_path = tmp_path / "mock_fixture.json"
    recorder.save_fixture(fixture_path)
    # Remove the recorded artifact so the CLI run proves it writes brief.md itself.
    (cli_artifacts / "brief.md").unlink()
    assert not (cli_artifacts / "brief.md").exists()

    # 1. Real CLI `hydramind run` with SQLite store and input-keyed fixture.
    cli_db = tmp_path / "cli.sqlite"
    parser = build_parser()
    args = parser.parse_args(
        [
            "run",
            str(workflow_path),
            "--provider",
            "mock",
            "--mock-fixture",
            str(fixture_path),
            "--input",
            "topic=CLI parity",
            "--session-store",
            "sqlite",
            "--store-path",
            str(cli_db),
            "--artifact-root",
            str(cli_artifacts),
        ]
    )
    # handle_run calls asyncio.run internally; run it in a worker thread inside async test.
    exit_code = await asyncio.to_thread(handle_run, args)
    assert exit_code == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["status"] == "completed"
    assert list(cli_out["summary_output"].keys()) == ["researcher", "analyst", "writer"]
    assert cli_out["summary_output"]["researcher"]["text"] == "CLI Researcher findings."
    assert cli_out["summary_output"]["analyst"]["text"] == "CLI Analyst prioritized insights."
    assert cli_out["summary_output"]["writer"]["text"] == "CLI Writer finished brief.md."
    assert (cli_artifacts / "brief.md").read_text(encoding="utf-8") == brief_text
    stored_cli = await SqliteSessionStore(cli_db).get(cli_out["session_id"])
    assert stored_cli is not None
    assert stored_cli.runtime_format == "node-execution-1"
    _assert_writer_artifact_proven(stored_cli)

    # 2. SQLite crash window A: crash right before writer runs (researcher & analyst committed).
    #    Rebuild Control/Orchestrator from SQLite -> researcher/analyst are NEVER re-invoked.
    resume_db = tmp_path / "resume-mid.sqlite"
    resume_artifacts = tmp_path / "resume-mid-artifacts"
    mid_calls: list[str] = []

    class _CrashOnWriterProvider(ModelProvider):
        name = "crash-on-writer"
        runtime_kind = ProviderRuntimeKind.UNKNOWN

        def __init__(self, *, crash_writer: bool) -> None:
            self._crash_writer = crash_writer
            self._writer_done_tool = False

        def resolve_model(self, role: str | None = None, model_hint: ModelHint = ModelHint.BALANCED) -> str:
            return f"mock-{role or 'default'}-{model_hint.value}"

        def context_limit(self, role: str | None = None) -> int:
            del role
            return 64_000

        async def complete(
            self,
            messages: list[Message],
            *,
            tools: list[ToolSpec] | None = None,
            system: str | None = None,
            role: str | None = None,
            model_hint: ModelHint = ModelHint.BALANCED,
            max_tokens: int | None = None,
        ) -> InvocationResult:
            del messages, tools, system, max_tokens
            mid_calls.append(role or "default")
            if role == "researcher":
                return InvocationResult(
                    content="Committed R",
                    stop_reason=StopReason.END_TURN,
                    model_id=self.resolve_model(role, model_hint),
                    provider_id=self.name,
                )
            if role == "analyst":
                return InvocationResult(
                    content="Committed A",
                    stop_reason=StopReason.END_TURN,
                    model_id=self.resolve_model(role, model_hint),
                    provider_id=self.name,
                )
            if self._crash_writer:
                raise RuntimeError("simulated worker crash before writer completion")
            if not self._writer_done_tool:
                self._writer_done_tool = True
                return InvocationResult(
                    content="writing after resume",
                    tool_calls=(
                        ToolCall(
                            id="resume-write",
                            name="artifact.write_text",
                            arguments={"path": "brief.md", "content": "Resumed brief"},
                        ),
                    ),
                    stop_reason=StopReason.TOOL_USE,
                    model_id=self.resolve_model(role, model_hint),
                    provider_id=self.name,
                )
            return InvocationResult(
                content="Committed W",
                stop_reason=StopReason.END_TURN,
                model_id=self.resolve_model(role, model_hint),
                provider_id=self.name,
            )

    bundle1 = build_runtime_bundle(
        workflow_path,
        provider=_CrashOnWriterProvider(crash_writer=True),
        env_file=None,
        session_store_kind="sqlite",
        store_path=resume_db,
        artifact_root=resume_artifacts,
    )
    session1 = await bundle1.agent.start_session(
        input_payload={"topic": "Resume mid"},
        orchestration=SessionOrchestration.DECLARED,
    )
    with pytest.raises(RuntimeError, match="simulated worker crash"):
        await bundle1.agent.run_session(session1.id)
    assert mid_calls == ["researcher", "analyst", "writer"]

    # Fresh bundle rebuilt from SQLite resumes and only runs writer.
    bundle2 = build_runtime_bundle(
        workflow_path,
        provider=_CrashOnWriterProvider(crash_writer=False),
        env_file=None,
        session_store_kind="sqlite",
        store_path=resume_db,
        artifact_root=resume_artifacts,
    )
    await bundle2.agent.run_session(session1.id)
    resumed = await SqliteSessionStore(resume_db).get(session1.id)
    assert resumed is not None
    assert resumed.status is SessionStatus.COMPLETED
    assert mid_calls == ["researcher", "analyst", "writer", "writer", "writer"]
    assert list(resumed.summary_output.keys()) == ["researcher", "analyst", "writer"]
    assert (resume_artifacts / "brief.md").read_text(encoding="utf-8") == "Resumed brief"
    assert resumed.runtime_format == "node-execution-1"
    _assert_writer_artifact_proven(resumed)

    # 3. SQLite crash window B: post-receipt / pre-final-commit crash on writer.
    #    Rebuilt runtime reclaims processing claim and finalizes with ZERO model/tool replay.
    receipt_db = tmp_path / "resume-receipt.sqlite"
    receipt_artifacts = tmp_path / "resume-receipt-artifacts"
    receipt_provider = _RecordingProvider(
        _write_brief_turns(
            researcher_text="R-receipt",
            analyst_text="A-receipt",
            brief_content="Post-receipt brief",
            writer_final="W-receipt",
        )
    )
    bundle_pre = build_runtime_bundle(
        workflow_path,
        provider=receipt_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=receipt_db,
        artifact_root=receipt_artifacts,
    )
    # Track exact artifact.write_text handler invocations.
    write_invocations = 0
    original_runner = bundle_pre.agent._tool_executor.tool_runner
    assert original_runner is not None

    class _CountingToolRunner:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def run_tool_calls(self, tool_calls: Any, *, context: Any = None) -> Any:
            nonlocal write_invocations
            for call in tool_calls:
                if call.name == "artifact.write_text":
                    write_invocations += 1
            return await self._inner.run_tool_calls(tool_calls, context=context)

    counting_executor = replace(
        bundle_pre.agent._tool_executor, tool_runner=_CountingToolRunner(original_runner)
    )
    bundle_pre.agent._tool_executor = counting_executor
    bundle_pre.agent._node_invoker._tool_executor = counting_executor

    # Crash right after writer's receipt is persisted (when building writer's final report).
    crashed_once = False
    original_report_builder = bundle_pre.agent._node_invoker._report_builder

    def _crash_on_writer_postprocess(
        node_key: str, agent_role: str, invocation: InvocationResult
    ) -> Any:
        nonlocal crashed_once
        if node_key == "writer" and not crashed_once:
            crashed_once = True
            raise RuntimeError("simulated crash after writer receipt before final commit")
        if original_report_builder is not None:
            return original_report_builder(node_key, agent_role, invocation)
        return default_report_builder(node_key, agent_role, invocation)

    bundle_pre.agent._node_invoker._report_builder = _crash_on_writer_postprocess
    session_r = await bundle_pre.agent.start_session(
        input_payload={"topic": "Resume post-receipt"},
        orchestration=SessionOrchestration.DECLARED,
    )
    with pytest.raises(RuntimeError, match="simulated crash after writer receipt"):
        await bundle_pre.agent.run_session(session_r.id, execution_owner="worker-crash-1")

    assert len(receipt_provider.calls) == 4
    assert write_invocations == 1
    crashed_state = await SqliteSessionStore(receipt_db).get(session_r.id)
    assert crashed_state is not None
    writer_attempt_before = crashed_state.nodes["writer"].latest_attempt()
    assert writer_attempt_before is not None
    assert writer_attempt_before.episode_receipt is not None
    assert writer_attempt_before.admitted_outcome is None

    # Rebuild completely fresh runtime from SQLite with an empty provider (any model call fails!).
    rebuilt_provider = _RecordingProvider([])
    bundle_post = build_runtime_bundle(
        workflow_path,
        provider=rebuilt_provider,
        env_file=None,
        session_store_kind="sqlite",
        store_path=receipt_db,
        artifact_root=receipt_artifacts,
    )
    post_tool_calls = 0

    class _ForbidToolReplayRunner:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def run_tool_calls(self, tool_calls: Any, *, context: Any = None) -> Any:
            nonlocal post_tool_calls
            post_tool_calls += len(tool_calls)
            raise AssertionError(f"unexpected tool replay {tool_calls!r} after receipt recovery")

    forbid_executor = replace(
        bundle_post.agent._tool_executor,
        tool_runner=_ForbidToolReplayRunner(bundle_post.agent._tool_executor.tool_runner),
    )
    bundle_post.agent._tool_executor = forbid_executor
    bundle_post.agent._node_invoker._tool_executor = forbid_executor
    await bundle_post.agent.run_session(session_r.id, execution_owner="worker-recover-2")

    recovered = await SqliteSessionStore(receipt_db).get(session_r.id)
    assert recovered is not None
    assert recovered.status is SessionStatus.COMPLETED
    assert rebuilt_provider.calls == []
    assert post_tool_calls == 0
    assert write_invocations == 1
    writer_attempt_after = recovered.nodes["writer"].latest_attempt()
    assert writer_attempt_after is not None
    assert writer_attempt_after.id == writer_attempt_before.id
    assert writer_attempt_after.trace_id == writer_attempt_before.trace_id
    assert list(recovered.summary_output.keys()) == ["researcher", "analyst", "writer"]
    assert recovered.summary_output["writer"]["text"] == "W-receipt"
    assert (receipt_artifacts / "brief.md").read_text(encoding="utf-8") == "Post-receipt brief"
    assert recovered.runtime_format == "node-execution-1"
    _assert_writer_artifact_proven(recovered)
