"""Focused tests for collaboration execution extraction."""

from __future__ import annotations

import json
from typing import Any

import pytest

import hydramind.orchestration.collaboration as collaboration_module
import hydramind.orchestration.collaboration_contracts as collaboration_contracts
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    ControlPlane,
    ExecutionLeaseMode,
    InMemorySessionStore,
    InteractionLogEventKind,
    InteractionLogRecord,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.gating import GateRegistry
from hydramind.harness import (
    InvocationResult,
    Message,
    MessageRole,
    ModelHint,
    StopReason,
    ToolSpec,
)
from hydramind.harness.provider import ModelProvider
from hydramind.mas import AgentSpec, SharedWorkspace, TeamSpec, UnexecutedProtocolError
from hydramind.memory import (
    AgentTurnMemoryObserver,
    InMemoryMemoryStore,
    MemoryScope,
    MemoryWriteAuthority,
)
from hydramind.observability import Emitter, ObservationEvent, ObservationEventKind
from hydramind.orchestration.agent import OrchestratorAgent
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
    CollaborationExecutor,
)
from hydramind.orchestration.collaboration_logging import NativeTeamInteractionLogger
from hydramind.orchestration.collaboration_team import NativeTeamExecutor
from tests.orchestration.plan001_wp0r_support import assignment, conclude


class _RecordingHarness(ModelProvider):
    name = "recording"

    def __init__(self) -> None:
        self.spawned_tools: dict[str, tuple[str, ...]] = {}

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
        del messages, system, model_hint, max_tokens
        role = role or "unknown"
        self.spawned_tools[role] = tuple(tool.name for tool in tools or ())
        return InvocationResult(
            provider_id=self.name,
            content=f"done-{role}",
            stop_reason=StopReason.END_TURN,
            model_id=f"model-{role}",
        )

    def resolve_model(
        self,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
    ) -> str:
        del model_hint
        return f"model-{role or 'unknown'}"

    def context_limit(self, role: str | None = None) -> int:
        del role
        return 10_000


class _SeedRecordingHarness(ModelProvider):
    """Records the ``parent_context.seed_messages`` threaded into each member.

    Lets the watershed test prove a PIPELINE member reads its predecessor's output
    while BROADCAST members stay independent. ``script`` optionally sequences a
    role's content per episode (a coordinator that assigns, then concludes);
    unscripted roles say ``done-{role}``. ``seed_by_role`` keeps the LAST
    episode's seed; ``seeds_by_role`` keeps every episode's.
    """

    name = "seed-recording"

    def __init__(self, script: dict[str, list[str]] | None = None) -> None:
        self.seed_by_role: dict[str, tuple[Message, ...]] = {}
        self.seeds_by_role: dict[str, list[tuple[Message, ...]]] = {}
        self._script = {role: list(lines) for role, lines in (script or {}).items()}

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
        del system, tools, model_hint, max_tokens
        role = role or "unknown"
        self.seed_by_role[role] = tuple(
            message
            for message in messages
            if message.role is MessageRole.ASSISTANT
        )
        self.seeds_by_role.setdefault(role, []).append(self.seed_by_role[role])
        queued = self._script.get(role)
        return InvocationResult(
            provider_id=self.name,
            content=queued.pop(0) if queued else f"done-{role}",
            stop_reason=StopReason.END_TURN,
            model_id=f"model-{role}",
        )

    def resolve_model(
        self,
        role: str | None = None,
        model_hint: ModelHint = ModelHint.BALANCED,
    ) -> str:
        del model_hint
        return f"model-{role or 'unknown'}"

    def context_limit(self, role: str | None = None) -> int:
        del role
        return 10_000


def _parsed(content: str) -> Any:
    """JSON-shaped content compares by value: Control commits it re-serialized."""

    try:
        return json.loads(content)
    except ValueError:
        return content


async def _wired_team_request(
    *,
    backend: ModelProvider,
    team: TeamSpec,
    emitter: Emitter | None = None,
    record_interaction_event=None,
    tools: list[ToolSpec] | None = None,
) -> tuple[CollaborationExecutor, CollaborationExecutionRequest]:
    """Wire an executor through the real child Harness and Control boundary."""

    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    node_config = {
        "execution_mode": "team",
        "mas_team": team.model_dump(mode="json"),
        "tools": [tool.name for tool in tools or ()],
    }
    workflow = WorkflowBlueprint(
        name=f"{team.id}-workflow",
        nodes=(
            WorkflowNodeSpec(
                key="collaborate",
                role="coordinator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config=node_config,
            ),
        ),
    )
    agent = OrchestratorAgent(
        provider=backend,
        control=control,
        workflow=workflow,
        emitter=emitter,
    )
    session = await agent.start_session()
    trace_id = "trace"
    execution = await control.open_node_execution(
        session.id,
        "collaborate",
        harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id=trace_id,
    )
    executor = CollaborationExecutor(
        execution=agent._execution,
        model_hint=ModelHint.BALANCED,
        emit_trace=agent._execution.emit_trace,
        record_interaction_event=(
            record_interaction_event
            if record_interaction_event is not None
            else control.record_interaction_event
        ),
    )
    request = CollaborationExecutionRequest(
        session_id=session.id,
        node_key="collaborate",
        execution_id=execution.id,
        trace_id=trace_id,
        messages=[Message(role=MessageRole.USER, content="work")],
        system="system",
        tools=tools,
        agent_role="coordinator",
        node_config=node_config,
        harness_id=agent._execution_harness.name,
        child_harness=agent._execution_harness,
    )
    return executor, request


async def _collect_team_events(
    topology: str,
    *,
    members: tuple[AgentSpec, ...],
    protocol: dict[str, Any] | None = None,
    workspace: SharedWorkspace | None = None,
    records: list[InteractionLogRecord] | None = None,
    script: dict[str, list[str]] | None = None,
) -> list[ObservationEvent]:
    """Run a team and capture every emitted ObservationEvent via a real Emitter.

    Drives the full executor -> emit_trace -> Emitter -> Observer path so the
    per-turn first-class events (with their ``actor`` attribution) can be
    asserted end-to-end (S99).
    """

    backend = _SeedRecordingHarness(script)
    collected: list[ObservationEvent] = []

    class _Collector:
        async def on_event(self, event: ObservationEvent) -> None:
            collected.append(event)

    emitter = Emitter([_Collector()])

    async def record_interaction_event(
        record: InteractionLogRecord,
    ) -> InteractionLogRecord:
        if records is None:
            raise AssertionError("unexpected interaction log record")
        records.append(record)
        return record

    team = TeamSpec(
        id=f"{topology}-events-team",
        members=members,
        protocol=protocol or {"topology": topology},
        workspace=workspace,
    )
    executor, request = await _wired_team_request(
        backend=backend,
        team=team,
        emitter=emitter,
        record_interaction_event=(
            record_interaction_event if records is not None else None
        ),
    )
    await executor.invoke_team(request)
    return collected


@pytest.mark.asyncio
async def test_multi_member_interaction_emits_per_member_turn_events() -> None:
    # DEV-16/25/34: a 2-member interaction is observable as per-member attributed
    # turns (actor=member.id), not a single MODEL_INVOKE.
    events = await _collect_team_events(
        "pipeline",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
    )

    started = [e for e in events if e.kind is ObservationEventKind.AGENT_TURN_STARTED]
    completed = [
        e for e in events if e.kind is ObservationEventKind.AGENT_TURN_COMPLETED
    ]
    messages = [e for e in events if e.kind is ObservationEventKind.AGENT_MESSAGE_SENT]

    assert [e.actor for e in started] == ["writer", "reviewer"]
    assert [e.actor for e in completed] == ["writer", "reviewer"]
    assert [e.actor for e in messages] == ["writer", "reviewer"]
    # Per-turn detail carries interaction identity + turn index (DEV-34).
    assert [e.detail["turn_index"] for e in started] == [0, 1]
    assert len({e.detail["interaction_id"] for e in started}) == 1
    # The team envelope remains observable separately from child model calls.
    assert (
        sum(
            1
            for e in events
            if e.kind is ObservationEventKind.MODEL_INVOKE_STARTED
            and e.detail.get("execution_mode") == "team"
        )
        == 1
    )


@pytest.mark.asyncio
async def test_workspace_id_is_visible_on_per_turn_events() -> None:
    events = await _collect_team_events(
        "pipeline",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        workspace=SharedWorkspace(id="draft-room", scope="team"),
    )

    started = [e for e in events if e.kind is ObservationEventKind.AGENT_TURN_STARTED]
    messages = [e for e in events if e.kind is ObservationEventKind.AGENT_MESSAGE_SENT]

    assert [e.detail["workspace_id"] for e in started] == [
        "draft-room",
        "draft-room",
    ]
    assert [e.detail["workspace_id"] for e in messages] == [
        "draft-room",
        "draft-room",
    ]


@pytest.mark.asyncio
async def test_native_team_records_control_owned_interaction_log() -> None:
    records: list[InteractionLogRecord] = []

    await _collect_team_events(
        "pipeline",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        workspace=SharedWorkspace(id="draft-room", scope="team"),
        records=records,
    )

    assert [record.event_kind for record in records] == [
        InteractionLogEventKind.INTERACTION_STARTED,
        InteractionLogEventKind.TURN_STARTED,
        InteractionLogEventKind.TURN_COMPLETED,
        InteractionLogEventKind.MESSAGE_SENT,
        InteractionLogEventKind.TURN_STARTED,
        InteractionLogEventKind.TURN_COMPLETED,
        InteractionLogEventKind.MESSAGE_SENT,
        InteractionLogEventKind.INTERACTION_COMPLETED,
    ]
    assert len({record.session_id for record in records}) == 1
    assert {record.node_key for record in records} == {"collaborate"}
    assert len({record.execution_id for record in records}) == 1
    assert {record.trace_id for record in records} == {"trace"}
    assert len({record.interaction_id for record in records}) == 1
    assert {record.team_id for record in records} == {"pipeline-events-team"}
    assert {record.workspace_id for record in records} == {"draft-room"}

    messages = [
        record
        for record in records
        if record.event_kind is InteractionLogEventKind.MESSAGE_SENT
    ]
    assert [record.actor for record in messages] == ["writer", "reviewer"]
    assert [record.turn_index for record in messages] == [0, 1]
    assert [record.content_preview for record in messages] == [
        "done-writer",
        "done-reviewer",
    ]
    assert records[0].detail["member_ids"] == ["writer", "reviewer"]


@pytest.mark.asyncio
async def test_interaction_log_records_bounded_message_preview() -> None:
    records: list[InteractionLogRecord] = []

    async def record_interaction_event(
        record: InteractionLogRecord,
    ) -> InteractionLogRecord:
        records.append(record)
        return record

    team = TeamSpec(
        id="team-long",
        members=(AgentSpec(id="writer", role="writer"),),
    )
    request = CollaborationExecutionRequest(
        session_id="sess",
        node_key="collaborate",
        execution_id="exec",
        trace_id="trace",
        messages=[Message(role=MessageRole.USER, content="work")],
        system="system",
        tools=None,
        agent_role="coordinator",
        node_config={"mas_team": team.model_dump(mode="json")},
        harness_id="HydraMindExecutionHarness",
        child_harness=None,
    )

    await NativeTeamInteractionLogger(record_interaction_event).message_sent(
        request=request,
        team=team,
        interaction_id="interaction-exec",
        workspace_id=None,
        actor="writer",
        turn_index=0,
        content="x" * 900,
        detail={"turn_index": 0},
    )

    assert len(records) == 1
    assert records[0].content_preview is not None
    assert len(records[0].content_preview) <= 160
    assert records[0].content_preview.endswith("...")


@pytest.mark.asyncio
async def test_coordinator_topology_emits_handoff_to_coordinator() -> None:
    # COORDINATOR: control is handed to the coordinator member -> AGENT_HANDOFF.
    # PLAN-20260809-001 WP2a: the coordinator acts first and again after the
    # assigned worker returns, so a handoff is emitted for each coordinator turn.
    events = await _collect_team_events(
        "coordinator",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="lead", role="lead"),
        ),
        protocol={
            "topology": "coordinator",
            "aggregation": "coordinator_summary",
            "coordinator_id": "lead",
        },
        script={"lead": [assignment("writer"), conclude("done")]},
    )
    handoffs = [e for e in events if e.kind is ObservationEventKind.AGENT_HANDOFF]
    assert [e.actor for e in handoffs] == ["lead", "lead"]
    assert [e.detail["handoff"] for e in handoffs] == ["coordinator", "coordinator"]
    turns = [e for e in events if e.kind is ObservationEventKind.AGENT_TURN_STARTED]
    assert [e.actor for e in turns] == ["lead", "writer", "lead"]


@pytest.mark.asyncio
async def test_agent_turn_observer_writes_agent_scoped_memory() -> None:
    # DEV-14: the AgentTurnMemoryObserver is a real MemoryScope.AGENT production
    # write path — each member's turn output lands under its own agent id.
    backend = _SeedRecordingHarness()
    store = InMemoryMemoryStore()
    emitter = Emitter([AgentTurnMemoryObserver(MemoryWriteAuthority(store))])

    team = TeamSpec(
        id="agent-memory-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol={"topology": "pipeline"},
    )
    executor, request = await _wired_team_request(
        backend=backend,
        team=team,
        emitter=emitter,
    )

    await executor.invoke_team(request)

    writer_entries = await store.scan(MemoryScope.AGENT, "writer")
    reviewer_entries = await store.scan(MemoryScope.AGENT, "reviewer")
    assert len(writer_entries) == 1
    assert len(reviewer_entries) == 1
    assert writer_entries[0].scope is MemoryScope.AGENT
    assert writer_entries[0].value["content_preview"] == "done-writer"
    assert writer_entries[0].metadata["source"] == "observability_agent_turn_projection"


async def _run_team_topology(
    topology: str,
) -> tuple[_SeedRecordingHarness, InvocationResult]:
    backend = _SeedRecordingHarness()

    team = TeamSpec(
        id=f"{topology}-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol={"topology": topology},
    )
    executor, request = await _wired_team_request(backend=backend, team=team)
    result = await executor.invoke_team(request)
    return backend, result


@pytest.mark.asyncio
async def test_pipeline_member_reads_predecessor_output() -> None:
    # The watershed: protocol.topology=PIPELINE makes member N read member N-1's
    # output (speaker-attributed via Message.name), driven solely by the kernel
    # scheduler — not a flat fan-out.
    backend, _ = await _run_team_topology("pipeline")
    assert backend.seed_by_role["writer"] == ()  # first member has no predecessor
    reviewer_seed = backend.seed_by_role["reviewer"]
    assert len(reviewer_seed) == 1
    assert reviewer_seed[0].name == "writer"
    assert reviewer_seed[0].content == "done-writer"
    assert reviewer_seed[0].role is MessageRole.ASSISTANT


@pytest.mark.asyncio
async def test_broadcast_members_stay_independent() -> None:
    # Same team, BROADCAST topology: members receive NO peer context — the
    # behavioural difference proves topology genuinely drives execution.
    backend, _ = await _run_team_topology("broadcast")
    assert backend.seed_by_role["writer"] == ()
    assert backend.seed_by_role["reviewer"] == ()


@pytest.mark.asyncio
async def test_coordinator_routes_workers_and_summary_aggregation_reduces() -> None:
    # COORDINATOR topology (PLAN-20260809-001 WP2a): the coordinator acts first
    # and its recorded assign selects ONE worker at a time; every worker return
    # goes back to the coordinator, which reads all committed messages; its
    # conclude ends the interaction and COORDINATOR_SUMMARY is that conclude's
    # summary (distinct from COLLECT's all-member list). Declared order is
    # (writer, reviewer, lead); the coordinator deliberately picks reviewer first.
    backend = _SeedRecordingHarness(
        {"lead": [assignment("reviewer"), assignment("writer"), conclude("lead verdict")]}
    )

    team = TeamSpec(
        id="coordinator-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
            AgentSpec(id="lead", role="lead"),
        ),
        protocol={
            "topology": "coordinator",
            "aggregation": "coordinator_summary",
            "coordinator_id": "lead",
        },
    )
    executor, request = await _wired_team_request(backend=backend, team=team)

    result = await executor.invoke_team(request)

    results = result.invocation.raw["mas_team"]["results"]
    assert [r["agent_id"] for r in results] == ["lead", "reviewer", "lead", "writer", "lead"]
    # A worker reads exactly the coordinator's assign that admitted it (WP2b:
    # relay-by-reference; nothing else is relayed here), never a peer's return;
    # the coordinator reads every committed message so far, including each
    # worker's return.
    assert [(m.name, _parsed(m.content)) for m in backend.seed_by_role["reviewer"]] == [
        ("lead", _parsed(assignment("reviewer"))),
    ]
    assert [(m.name, _parsed(m.content)) for m in backend.seed_by_role["writer"]] == [
        ("lead", _parsed(assignment("writer"))),
    ]
    # Committed coordinator content is the compact re-serialization of the
    # JSON it produced (agent_invocation.default_report_builder), so compare parsed.
    assert [
        [(m.name, _parsed(m.content)) for m in seed] for seed in backend.seeds_by_role["lead"]
    ] == [
        [],
        [("lead", _parsed(assignment("reviewer"))), ("reviewer", "done-reviewer")],
        [
            ("lead", _parsed(assignment("reviewer"))),
            ("reviewer", "done-reviewer"),
            ("lead", _parsed(assignment("writer"))),
            ("writer", "done-writer"),
        ],
    ]

    # COORDINATOR_SUMMARY reduces the team result to the coordinator's conclude.
    aggregation = result.invocation.raw["mas_team"]["aggregation"]
    assert aggregation["strategy"] == "coordinator_summary"
    assert aggregation["coordinator_id"] == "lead"
    assert aggregation["summary"] == "lead verdict"


@pytest.mark.asyncio
async def test_broadcast_aggregation_is_collect() -> None:
    # COLLECT keeps every member's result; aggregation marks the strategy as collect
    # (distinct from the coordinator-summary reduction).
    _, result = await _run_team_topology("broadcast")
    aggregation = result.invocation.raw["mas_team"]["aggregation"]
    assert aggregation["strategy"] == "collect"
    assert "summary" not in aggregation
    assert len(result.invocation.raw["mas_team"]["results"]) == 2


async def _run_team(
    *,
    members: tuple[AgentSpec, ...],
    protocol: dict[str, Any],
    script: dict[str, list[str]] | None = None,
) -> tuple[_SeedRecordingHarness, InvocationResult]:
    backend = _SeedRecordingHarness(script)

    team = TeamSpec(id="mode-team", members=members, protocol=protocol)
    executor, request = await _wired_team_request(backend=backend, team=team)
    result = await executor.invoke_team(request)
    return backend, result


@pytest.mark.asyncio
async def test_debate_team_fails_closed_before_any_member_runs() -> None:
    # PLAN-20260809-001 WP1 group D: DEBATE is no longer executed. The executor
    # backstop rejects the team before any member is spawned; nothing round-robins.
    backend = _SeedRecordingHarness()
    team = TeamSpec(
        id="mode-team",
        members=(AgentSpec(id="pro", role="pro"), AgentSpec(id="con", role="con")),
        protocol={"mode": "debate", "topology": "broadcast"},
    )
    # Workflow admission (session start) already fails closed on the team, so no
    # executor is ever wired for it and no member harness call is recorded.
    with pytest.raises(UnexecutedProtocolError, match="mode='debate' is not executed"):
        executor, request = await _wired_team_request(backend=backend, team=team)
        await executor.invoke_team(request)
    assert backend.seed_by_role == {}


@pytest.mark.asyncio
async def test_vote_tallies_and_majority_picks_plurality_and_emits_agent_vote() -> None:
    # 3 voters; two share a role -> same content -> same vote -> plurality.
    events = await _collect_team_events(
        "broadcast",
        members=(
            AgentSpec(id="v1", role="yes"),
            AgentSpec(id="v2", role="yes"),
            AgentSpec(id="v3", role="no"),
        ),
        protocol={
            "mode": "vote",
            "topology": "broadcast",
            "aggregation": "vote",
            "arbitration": "majority",
            "vote_options": ("done-yes", "done-no"),
        },
    )
    votes = [e for e in events if e.kind is ObservationEventKind.AGENT_VOTE]
    # AGENT_VOTE emitted once per voter, attributed to the voter.
    assert [e.actor for e in votes] == ["v1", "v2", "v3"]
    assert votes[0].detail["vote"] == "done-yes"
    # S3b: canonical vote rides alongside raw without removing the raw key.
    assert votes[0].detail["vote_canonical"] == "done-yes"

    backend, result = await _run_team(
        members=(
            AgentSpec(id="v1", role="yes"),
            AgentSpec(id="v2", role="yes"),
            AgentSpec(id="v3", role="no"),
        ),
        protocol={
            "mode": "vote",
            "topology": "broadcast",
            "aggregation": "vote",
            "arbitration": "majority",
            "vote_options": ("done-yes", "done-no"),
        },
    )
    del backend
    aggregation = result.invocation.raw["mas_team"]["aggregation"]
    assert aggregation["strategy"] == "vote"
    # Tally keys are CANONICAL vote values (not raw content.strip()).
    assert aggregation["tally"] == {"done-yes": 2, "done-no": 1}
    assert aggregation["winner"] == "done-yes"
    assert aggregation["winner_count"] == 2
    # S3b typed-derived keys: no tie, no invalid votes, all per-voter records.
    assert aggregation["tie"] is False
    assert aggregation["tied_options"] == []
    assert aggregation["invalid"] == []
    assert [v["agent_id"] for v in aggregation["votes"]] == ["v1", "v2", "v3"]
    assert all(v["valid"] for v in aggregation["votes"])


@pytest.mark.asyncio
async def test_vote_majority_tie_without_admitted_decision_fails_closed() -> None:
    # Canonical alpha-first ordering is not an admitted arbitration decision.
    with pytest.raises(RuntimeError, match="tied vote"):
        await _run_team(
            members=(
                AgentSpec(id="v1", role="bbb"),
                AgentSpec(id="v2", role="aaa"),
            ),
            protocol={
                "mode": "vote",
                "topology": "broadcast",
                "aggregation": "vote",
                "arbitration": "majority",
                "vote_options": ("done-aaa", "done-bbb"),
            },
        )


@pytest.mark.asyncio
async def test_delegation_team_fails_closed_before_any_member_runs() -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION/COORDINATOR was TEAM/COORDINATOR
    # under a second label and left the executed envelope like DEBATE (WP1).
    # Workflow admission (session start) fails closed on the team, so no
    # executor is ever wired for it and no member harness call is recorded.
    backend = _SeedRecordingHarness({"boss": [assignment("delegate", "do X")]})
    team = TeamSpec(
        id="mode-team",
        members=(AgentSpec(id="delegate", role="delegate"), AgentSpec(id="boss", role="boss")),
        protocol={"mode": "delegation", "topology": "coordinator", "coordinator_id": "boss"},
    )
    with pytest.raises(UnexecutedProtocolError, match="mode='delegation' is not executed"):
        executor, request = await _wired_team_request(backend=backend, team=team)
        await executor.invoke_team(request)
    assert backend.seed_by_role == {}


def test_orchestrator_no_longer_owns_collaboration_method_bodies() -> None:
    assert not hasattr(OrchestratorAgent, "_invoke_team")
    assert not hasattr(OrchestratorAgent, "_run_team_member")
    assert not hasattr(OrchestratorAgent, "_drain_subagent_tool_calls")
    assert hasattr(CollaborationExecutor, "invoke_team")
    # S98: the legacy subagent_group collaboration path is retired.
    assert not hasattr(CollaborationExecutor, "invoke_legacy_subagent_group")
    assert not hasattr(CollaborationExecutor, "_run_group_subagent")


def test_native_team_execution_lives_on_team_boundary() -> None:
    assert hasattr(NativeTeamExecutor, "invoke")
    assert (
        collaboration_module.CollaborationExecutionRequest
        is collaboration_contracts.CollaborationExecutionRequest
    )
    assert "_run_team_member" not in collaboration_module.__dict__
    assert "_team_spec_from_config" not in collaboration_module.__dict__
    assert "_team_detail" not in collaboration_module.__dict__
    assert "_team_origin" not in collaboration_module.__dict__
    assert "_tools_for_agent" not in collaboration_module.__dict__


@pytest.mark.asyncio
async def test_team_execution_filters_tools_per_member() -> None:
    backend = _RecordingHarness()
    events: list[tuple[ObservationEventKind, dict[str, Any]]] = []

    class _Collector:
        async def on_event(self, event: ObservationEvent) -> None:
            events.append((event.kind, event.detail))

    emitter = Emitter([_Collector()])
    team = TeamSpec(
        id="tool-team",
        tools=("search.web", "image.generate"),
        members=(
            AgentSpec(id="researcher", role="researcher", tools=("search.web",)),
            AgentSpec(id="designer", role="designer", tools=("image.generate",)),
        ),
    )
    executor, request = await _wired_team_request(
        backend=backend,
        team=team,
        emitter=emitter,
        tools=[
            ToolSpec(name="search.web", description="search"),
            ToolSpec(name="image.generate", description="image"),
        ],
    )

    result = await executor.invoke_team(request)

    assert backend.spawned_tools == {
        "researcher": ("search.web",),
        "designer": ("image.generate",),
    }
    assert result.invocation.raw["mas_team"]["team_id"] == "tool-team"
    assert [
        detail["execution_mode"]
        for kind, detail in events
        if kind is ObservationEventKind.MODEL_INVOKE_STARTED
        and "execution_mode" in detail
    ] == ["team"]
