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
from hydramind.control.interaction_state import durable_interaction_id, durable_message_id
from hydramind.control.states import SessionOrchestration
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
from hydramind.mas import (
    ORCHESTRATOR_ACTOR_ID,
    AgentSpec,
    SharedWorkspace,
    TeamSpec,
    UnexecutedProtocolError,
)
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
    role's content per episode (an orchestrator that assigns, then concludes);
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


def _hub_seed(message: Message) -> tuple[str | None, str, Any]:
    """(sender, header id, parsed body) of one orchestrator seed message (WP4d, R8)."""

    header, body = message.content.split("\n", 1)
    assert header.startswith("[message id: ") and header.endswith("]"), header
    return (message.name, header[len("[message id: ") : -1], _parsed(body))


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
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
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
        assignment_id=execution.assignment_id,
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
        assignment_id='assignment-fixture',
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
async def test_autonomous_orchestration_emits_handoff_to_the_orchestrator() -> None:
    # Autonomous orchestration (ADR-0013): control returns to the orchestrator's
    # own turn -> AGENT_HANDOFF, attributed to the reserved orchestrator actor.
    # The orchestrator acts first and again after the assigned sub-agent
    # returns, so a handoff is emitted for each orchestrator turn. Its scripted
    # lines are keyed by the node role ("coordinator" in the wired request).
    events = await _collect_team_events(
        "autonomous",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="helper", role="helper"),
        ),
        protocol={
            "orchestration": "autonomous",
            "topology": "broadcast",
            "aggregation": "coordinator_summary",
        },
        script={"coordinator": [assignment("writer"), conclude("done")]},
    )
    handoffs = [e for e in events if e.kind is ObservationEventKind.AGENT_HANDOFF]
    assert [e.actor for e in handoffs] == [ORCHESTRATOR_ACTOR_ID, ORCHESTRATOR_ACTOR_ID]
    assert [e.detail["handoff"] for e in handoffs] == ["orchestrator", "orchestrator"]
    turns = [e for e in events if e.kind is ObservationEventKind.AGENT_TURN_STARTED]
    assert [e.actor for e in turns] == [ORCHESTRATOR_ACTOR_ID, "writer", ORCHESTRATOR_ACTOR_ID]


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
    # output (speaker-attributed via Message.name), driven solely by the protocol
    # semantics (``hydramind.mas.protocol_semantics``) — not a flat fan-out.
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
async def test_orchestrator_routes_sub_agents_and_summary_aggregation_reduces() -> None:
    # Autonomous orchestration (PLAN-20260809-001 WP2a/WP4b, ADR-0013): the
    # orchestrator's own turn acts first and its recorded assign selects ONE
    # sub-agent at a time; every return goes back to the orchestrator, which
    # reads all committed messages; its conclude ends the interaction and
    # COORDINATOR_SUMMARY is that conclude's summary (distinct from COLLECT's
    # all-member list). Declared roster order is (writer, reviewer); the
    # orchestrator deliberately picks reviewer first. Its model effects run
    # under the node's role ("coordinator"), its messages under the reserved
    # actor id.
    hub = ORCHESTRATOR_ACTOR_ID
    backend = _SeedRecordingHarness(
        {"coordinator": [assignment("reviewer"), assignment("writer"), conclude("lead verdict")]}
    )

    team = TeamSpec(
        id="autonomous-team",
        members=(
            AgentSpec(id="writer", role="writer"),
            AgentSpec(id="reviewer", role="reviewer"),
        ),
        protocol={
            "orchestration": "autonomous",
            "topology": "broadcast",
            "aggregation": "coordinator_summary",
        },
    )
    executor, request = await _wired_team_request(backend=backend, team=team)

    result = await executor.invoke_team(request)

    results = result.invocation.raw["mas_team"]["results"]
    assert [r["agent_id"] for r in results] == [hub, "reviewer", hub, "writer", hub]
    assert [r["role"] for r in results if r["agent_id"] == hub] == ["coordinator"] * 3
    # A sub-agent reads exactly the orchestrator's assign that admitted it (WP2b:
    # relay-by-reference; nothing else is relayed here), never a peer's return;
    # the orchestrator reads every committed message so far, including each
    # sub-agent's return.
    assert [(m.name, _parsed(m.content)) for m in backend.seed_by_role["reviewer"]] == [
        (hub, _parsed(assignment("reviewer"))),
    ]
    assert [(m.name, _parsed(m.content)) for m in backend.seed_by_role["writer"]] == [
        (hub, _parsed(assignment("writer"))),
    ]
    # Committed orchestrator content is the compact re-serialization of the
    # JSON it produced (agent_invocation.default_report_builder), so compare parsed.
    # WP4d R8: the orchestrator reads each committed message under Control's
    # durable id (a header line it can copy into ``context_refs``).
    interaction_id = durable_interaction_id(request.session_id, request.node_key, request.assignment_id)

    def _id(turn_index: int, sender: str) -> str:
        return durable_message_id(interaction_id, turn_index, sender)

    assert [
        [_hub_seed(m) for m in seed] for seed in backend.seeds_by_role["coordinator"]
    ] == [
        [],
        [
            (hub, _id(0, hub), _parsed(assignment("reviewer"))),
            ("reviewer", _id(1, "reviewer"), "done-reviewer"),
        ],
        [
            (hub, _id(0, hub), _parsed(assignment("reviewer"))),
            ("reviewer", _id(1, "reviewer"), "done-reviewer"),
            (hub, _id(2, hub), _parsed(assignment("writer"))),
            ("writer", _id(3, "writer"), "done-writer"),
        ],
    ]

    # COORDINATOR_SUMMARY reduces the team result to the orchestrator's conclude.
    aggregation = result.invocation.raw["mas_team"]["aggregation"]
    assert aggregation["strategy"] == "coordinator_summary"
    assert aggregation["summary"] == "lead verdict"
    assert "coordinator_id" not in aggregation
    assert result.invocation.raw["mas_team"]["orchestrator_role"] == "coordinator"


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
async def test_vote_team_fails_closed_before_any_member_runs() -> None:
    # PLAN-20260809-001 WP4c (2026-09-27): VOTE left the executed envelope like
    # DEBATE (WP1) and DELEGATION (WP2b). Workflow admission (session start)
    # fails closed on the team naming every unexecuted axis, so no executor is
    # ever wired for it, no member harness call is recorded and no vote event exists.
    backend = _SeedRecordingHarness()
    team = TeamSpec(
        id="mode-team",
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
        },
    )
    with pytest.raises(UnexecutedProtocolError) as guard:
        executor, request = await _wired_team_request(backend=backend, team=team)
        await executor.invoke_team(request)
    assert guard.value.violations == (
        "mode='vote' is not executed",
        "aggregation='vote' is not executed",
        "arbitration='majority' is not executed",
    )
    assert backend.seed_by_role == {}
    assert not hasattr(ObservationEventKind, "AGENT_VOTE")


@pytest.mark.asyncio
async def test_delegation_team_fails_closed_before_any_member_runs() -> None:
    # PLAN-20260809-001 WP2b (D1-a): DELEGATION named the member-led hub recipe
    # under a second label and left the executed envelope like DEBATE (WP1).
    # Workflow admission (session start) fails closed on the team, so no
    # executor is ever wired for it and no member harness call is recorded.
    backend = _SeedRecordingHarness({"boss": [assignment("delegate", "do X")]})
    team = TeamSpec(
        id="mode-team",
        members=(AgentSpec(id="delegate", role="delegate"), AgentSpec(id="boss", role="boss")),
        protocol={"mode": "delegation"},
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
