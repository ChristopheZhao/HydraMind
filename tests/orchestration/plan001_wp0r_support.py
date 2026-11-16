"""Assembly helpers for the PLAN-20260809-001 WP0R production RED module.

Everything here wires the REAL production entry
``OrchestratorAgent.run_session -> AgentNodeInvoker -> NativeTeamExecutor ->
Control child admission -> shared ExecutionHarness -> node result binding ->
GateResult -> Control commit`` with two observation seams that live entirely in
the test process:

* :class:`ScriptedTeamProvider` — the model seam. It records every child model
  effect (actor, peer messages seen, produced content) in arrival order and lets
  a test script what the orchestrator "says" on its team turns (an assignment, a
  conclude, a malformed decision) per episode.
* :class:`RecordingHarness` — a subclass of the production
  ``HydraMindExecutionHarness`` that records every child episode it runs (so the
  recursive-harness path is observable) and can kill a named worker before its
  first model effect (a hard crash that bypasses ``except Exception``).
* Parent kills (``run_attempt``): before a named worker's admission, before one
  exact ``(actor, turn_index)`` admission, or before the completion commit —
  the crash windows the R-07 resume cases need (PLAN-001 WP2b).

Under ADR-0013 (PLAN-001 WP4b) the hub is the session orchestrator itself: the
team node's assign/conclude turns are the orchestrator's own child episodes,
recorded under the reserved actor id ``ORCHESTRATOR`` with the node's role. The
roster holds only the two sub-agents; the one executed hub recipe is
``team/autonomous`` (``orchestration="autonomous"``, ``coordinator_summary``).
The node's role is set to the same string as the hub actor id so the model seam
records the orchestrator's effects under that id.

No scheduler or Control helper is called directly by the RED assertions; these
helpers only observe.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    GoalWorkflowProposal,
    InMemorySessionStore,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.control_plane import RuntimeDecision
from hydramind.control.episode_contracts import ExecutionEpisodeResult
from hydramind.control.interaction_state import DurableInteraction
from hydramind.control.states import NodeStatus, SessionOrchestration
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
from hydramind.mas import ORCHESTRATOR_ACTOR_ID, AgentSpec, CollaborationProtocol, TeamSpec
from hydramind.orchestration.agent import (
    ExecutionHarnessDependencies,
    OrchestratorAgent,
)
from hydramind.orchestration.builtin_prompts.orchestrator import MESSAGE_ID_HEADER_TEMPLATE
from hydramind.orchestration.execution_harness import (
    ExecutionEpisodeRequest,
    HydraMindExecutionHarness,
)
from tests.goal_control import goal_execution_profile

NODE_KEY = "collaborate"
TEAM_ID = "hub-team"
ORCHESTRATOR = ORCHESTRATOR_ACTOR_ID
WORKER_A = "worker_a"
WORKER_B = "worker_b"
WORKERS = (WORKER_A, WORKER_B)

TEAM_AUTONOMOUS = "team/autonomous"
HUB_RECIPES = (TEAM_AUTONOMOUS,)

ProbeFn = Callable[[str], Awaitable[dict[str, Any]]]
ScriptLine = str | Callable[[list[Message]], str]
"""What a scripted actor says: a fixed line, or a function of the seed it was handed."""


class HardCrash(BaseException):
    """A killed worker: not an ``Exception`` so no fail handler runs."""


# --- orchestrator output --------------------------------------------------------


def assignment(target: str, instruction: str = "solve the delegated task") -> str:
    """What the orchestrator says to pick ONE sub-agent.

    Emits the canonical shape the typed projection parses (PLAN-001 WP2a,
    ``hydramind.mas.coordination_decision.parse_coordination_decision``):
    ``target`` AND ``instruction`` are required. No RED asserts on the field
    names, only on which actors then act.
    """

    return json.dumps(
        {"assignment": {"instruction": instruction, "target": target}}, sort_keys=True
    )


def conclude(summary: str = "orchestrator concluded the interaction") -> str:
    """What the orchestrator says to finish the interaction."""

    return json.dumps({"conclude": {"summary": summary}}, sort_keys=True)


def default_output(actor: str) -> str:
    return f"done-{actor}"


def header_message_id(content: str) -> str | None:
    """The durable id a hub-seed message shows in its header line, or ``None`` (WP4d, R8)."""

    prefix, suffix = MESSAGE_ID_HEADER_TEMPLATE.split("{message_id}")
    first = content.split("\n", 1)[0]
    if first.startswith(prefix) and first.endswith(suffix) and len(first) > len(prefix + suffix):
        return first[len(prefix) : len(first) - len(suffix)]
    return None


def seen_message_id(messages: list[Message], sender: str) -> str:
    """The id the orchestrator's OWN seed shows for ``sender``'s latest committed message."""

    for message in reversed(messages):
        if message.role is MessageRole.ASSISTANT and message.name == sender:
            found = header_message_id(message.content)
            if found is not None:
                return found
    raise LookupError(f"the seed shows no message id for {sender!r}")


# --- effect log ---------------------------------------------------------------


@dataclass(frozen=True)
class EffectRecord:
    """One observed production event, in arrival order."""

    kind: str
    actor: str
    turn_index: int | None = None
    content: str = ""
    peer_messages: tuple[tuple[str, str], ...] = ()
    messages: tuple[tuple[str, str, str], ...] = ()
    claim: dict[str, Any] = field(default_factory=dict)


class EffectLog:
    """Ordered record of admissions, child episodes, crashes and model effects."""

    def __init__(self) -> None:
        self.records: list[EffectRecord] = []

    def append(self, record: EffectRecord) -> None:
        self.records.append(record)

    def of_kind(self, kind: str) -> tuple[EffectRecord, ...]:
        return tuple(record for record in self.records if record.kind == kind)

    def model_actors(self) -> tuple[str, ...]:
        """Actor id of every child model effect, in the order they happened."""

        return tuple(record.actor for record in self.of_kind("model"))

    def worker_model_actors(self, hub: str = ORCHESTRATOR) -> tuple[str, ...]:
        return tuple(actor for actor in self.model_actors() if actor != hub)

    def model_effects(self, actor: str) -> tuple[EffectRecord, ...]:
        return tuple(record for record in self.of_kind("model") if record.actor == actor)

    def peer_contents_seen_by(self, actor: str) -> tuple[tuple[str, ...], ...]:
        """Per episode of ``actor``: the peer (assistant) message contents it saw."""

        return tuple(
            tuple(content for _sender, content in record.peer_messages)
            for record in self.model_effects(actor)
        )

    def messages_seen_by(self, actor: str) -> tuple[tuple[tuple[str, str, str], ...], ...]:
        """Per episode of ``actor``: EVERY message it started from, as (role, sender, content)."""

        return tuple(record.messages for record in self.model_effects(actor))

    def peer_senders_seen_by(self, actor: str) -> tuple[tuple[str, ...], ...]:
        return tuple(
            tuple(sender for sender, _content in record.peer_messages)
            for record in self.model_effects(actor)
        )

    def trajectory(self) -> tuple[str, ...]:
        """Compact human-readable trace for assertion messages."""

        return tuple(
            f"{record.kind}:{record.actor}"
            + (f"@{record.turn_index}" if record.turn_index is not None else "")
            for record in self.records
        )


# --- model seam --------------------------------------------------------------------


class ScriptedTeamProvider(ModelProvider):
    """Records every child model effect and scripts what each actor says.

    ``role`` on ``complete`` is the actor's declared role; hub teams declare
    ``role == id`` for every sub-agent and the node's role is ``ORCHESTRATOR``,
    so the recorded actor IS the actor id.
    """

    name = "plan001-wp0r-provider"

    def __init__(
        self,
        *,
        log: EffectLog,
        script: dict[str, Iterable[ScriptLine]] | None = None,
        probe: ProbeFn | None = None,
    ) -> None:
        self._log = log
        self._script: dict[str, deque[ScriptLine]] = {
            actor: deque(lines) for actor, lines in (script or {}).items()
        }
        self._probe = probe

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
        del tools, system, model_hint, max_tokens
        actor = role or "unknown"
        peers = tuple(
            (message.name or "", message.content)
            for message in messages
            if message.role is MessageRole.ASSISTANT
        )
        claim = await self._probe(actor) if self._probe is not None else {}
        queued = self._script.get(actor)
        line: ScriptLine = queued.popleft() if queued else default_output(actor)
        content = line(messages) if callable(line) else line
        self._log.append(
            EffectRecord(
                kind="model",
                actor=actor,
                content=content,
                peer_messages=peers,
                messages=tuple(
                    (message.role.value, message.name or "", message.content)
                    for message in messages
                ),
                claim=claim,
            )
        )
        return InvocationResult(
            provider_id=self.name,
            content=content,
            stop_reason=StopReason.END_TURN,
            model_id=f"model-{actor}",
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


# --- harness seam -----------------------------------------------------------------


def _turn_index_from_trace(trace_id: str) -> int | None:
    marker = ":child:"
    if marker not in trace_id:
        return None
    tail = trace_id.split(marker, 1)[1]
    try:
        return int(tail.split(":", 1)[0])
    except ValueError:
        return None


class RecordingHarness(HydraMindExecutionHarness):
    """The production harness, plus an episode log and a scripted worker kill."""

    def __init__(
        self,
        *,
        deps: ExecutionHarnessDependencies,
        log: EffectLog,
        crash_actors: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(
            provider=deps.provider,
            emitter=deps.emitter,
            max_tool_rounds=deps.max_tool_rounds,
        )
        self._log = log
        self._crash_actors = crash_actors

    async def run_episode(
        self, request: ExecutionEpisodeRequest
    ) -> ExecutionEpisodeResult:
        actor = request.agent.id
        turn_index = _turn_index_from_trace(request.trace.trace_id)
        if turn_index is None:
            self._log.append(EffectRecord(kind="parent_episode", actor=actor))
            return await super().run_episode(request)
        if actor in self._crash_actors:
            self._log.append(EffectRecord(kind="crash", actor=actor, turn_index=turn_index))
            raise HardCrash(f"{actor} killed before its first model effect")
        self._log.append(EffectRecord(kind="child_episode", actor=actor, turn_index=turn_index))
        return await super().run_episode(request)


# --- team recipes ----------------------------------------------------------------


def hub_members(*ids: str) -> tuple[AgentSpec, ...]:
    return tuple(AgentSpec(id=member_id, role=member_id) for member_id in ids)


def hub_team(recipe: str) -> TeamSpec:
    """The autonomous recipe under test: roster [A, B], hub = the orchestrator."""

    if recipe != TEAM_AUTONOMOUS:
        raise ValueError(f"unknown hub recipe {recipe!r}")
    return TeamSpec(
        id=TEAM_ID,
        members=hub_members(WORKER_A, WORKER_B),
        protocol=CollaborationProtocol(
            orchestration="autonomous",
            mode="team",
            topology="broadcast",
            aggregation="coordinator_summary",
        ),
    )


def blueprint(team: TeamSpec, *, name: str = "plan001-wp0r") -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name=name,
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role=ORCHESTRATOR,
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={
                    "execution_mode": "team",
                    "mas_team": team.model_dump(mode="json"),
                },
            ),
        ),
    )


def gate_fn() -> Any:
    return GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn()


# --- session assembly --------------------------------------------------------------


@dataclass
class HubSession:
    """One admitted session over one hub team, shared across attempts."""

    store: InMemorySessionStore
    service: SessionService
    control: ControlPlane
    session_id: str
    interaction_id: str
    team: TeamSpec
    current_log: EffectLog = field(default_factory=EffectLog)
    crash_before_admission: frozenset[str] = frozenset()
    crash_before_admission_at: frozenset[tuple[str, int]] = frozenset()
    crash_before_completion: bool = False

    async def interaction(self) -> DurableInteraction | None:
        return await self.control.get_durable_interaction(self.session_id, self.interaction_id)

    async def node_status(self) -> NodeStatus:
        session = await self.service.get_session(self.session_id)
        return session.nodes[NODE_KEY].status

    async def parent_execution_id(self) -> str:
        session = await self.service.get_session(self.session_id)
        attempt = session.nodes[NODE_KEY].latest_attempt()
        assert attempt is not None
        return attempt.id

    async def recover_after_crash(self) -> None:
        """What the queued runtime does for an expired attempt: recover leases."""

        future = datetime.now(UTC) + timedelta(seconds=600)
        await self.service.recover_expired_turn_leases(self.session_id, as_of=future)
        await self.service.recover_expired_node_executions(self.session_id, as_of=future)


@dataclass
class AttemptRun:
    log: EffectLog
    decision: RuntimeDecision | None
    # ``error`` is a killed worker (HardCrash); ``runtime_error`` is an error the
    # episode raised, which Control aborts and re-raises (ADR-0015 D6).
    error: BaseException | None
    runtime_error: Exception | None = None


async def open_hub_session(
    team: TeamSpec,
    *,
    orchestration: SessionOrchestration = SessionOrchestration.DECLARED,
) -> HubSession:
    store = InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=lambda _proposal: None)
    control = ControlPlane(service, gate_fn=gate_fn())
    if orchestration is SessionOrchestration.AUTONOMOUS:
        session = await service.create_goal_session(
            GoalWorkflowProposal(goal={"objective": "team work"}, blueprint=blueprint(team)),
            orchestration=orchestration,
            effective_execution_profile=goal_execution_profile(),
        )
    else:
        session = await service.create_session(blueprint(team), orchestration=orchestration)
    hub = HubSession(
        store=store,
        service=service,
        control=control,
        session_id=session.id,
        interaction_id=durable_interaction_id(session.id, NODE_KEY, session.nodes[NODE_KEY].assignment_id),
        team=team,
    )
    _install_admission_spy(hub)
    _install_completion_spy(hub)
    return hub


def _install_admission_spy(hub: HubSession) -> None:
    """Observe Control admissions in the same ordered log as the effects."""

    original = hub.control.admit_child_execution

    async def spy(session_id: str, **kwargs: Any) -> DurableInteraction:
        actor = str(kwargs["actor_id"])
        turn_index = int(kwargs["turn_index"])
        if actor in hub.crash_before_admission or (actor, turn_index) in (
            hub.crash_before_admission_at
        ):
            # The parent died after the previous commit and before this
            # actor's claim: no durable turn exists for it yet.
            hub.current_log.append(EffectRecord(kind="crash", actor=actor, turn_index=turn_index))
            raise HardCrash(f"parent killed before admitting {actor} at turn {turn_index}")
        admitted = await original(session_id, **kwargs)
        turn = admitted.turn_by_index(int(kwargs["turn_index"]))
        hub.current_log.append(
            EffectRecord(
                kind="admit",
                actor=str(kwargs["actor_id"]),
                turn_index=int(kwargs["turn_index"]),
                claim={
                    "status": turn.status.value if turn is not None else None,
                    "leased": turn is not None and turn.turn_lease_token is not None,
                },
            )
        )
        return admitted

    hub.control.admit_child_execution = spy  # type: ignore[method-assign]


def _install_completion_spy(hub: HubSession) -> None:
    """Kill the parent between the last child commit and the completion commit."""

    original = hub.control.commit_interaction_result

    async def spy(session_id: str, **kwargs: Any) -> DurableInteraction:
        if hub.crash_before_completion:
            hub.crash_before_completion = False
            hub.current_log.append(EffectRecord(kind="crash", actor="completion"))
            raise HardCrash("parent killed before the completion commit")
        committed = await original(session_id, **kwargs)
        hub.current_log.append(EffectRecord(kind="complete", actor="completion"))
        return committed

    hub.control.commit_interaction_result = spy  # type: ignore[method-assign]


def _probe_for(hub: HubSession) -> ProbeFn:
    async def probe(actor: str) -> dict[str, Any]:
        interaction = await hub.interaction()
        if interaction is None:
            return {"turn_index": None, "status": None, "leased": False}
        pending = [
            turn
            for turn in interaction.turns
            if turn.agent_id == actor and turn.status.value == "pending"
        ]
        if not pending:
            return {"turn_index": None, "status": None, "leased": False}
        turn = max(pending, key=lambda item: item.turn_index)
        return {
            "turn_index": turn.turn_index,
            "status": turn.status.value,
            "leased": turn.turn_lease_token is not None,
            "lease_owner": turn.turn_lease_owner,
        }

    return probe


async def run_attempt(
    hub: HubSession,
    *,
    script: dict[str, Iterable[ScriptLine]] | None = None,
    crash_actors: Iterable[str] = (),
    crash_before_admission: Iterable[str] = (),
    crash_before_admission_at: Iterable[tuple[str, int]] = (),
    crash_before_completion: bool = False,
    owner: str | None = None,
    lease_ttl_seconds: int = 1,
) -> AttemptRun:
    """Drive one node attempt through ``OrchestratorAgent.run_session``.

    ``crash_actors`` kills the named worker inside its admitted child episode
    (a durable PENDING turn with a lease exists). ``crash_before_admission``
    kills the parent before the named worker is even claimed (no durable turn);
    ``crash_before_admission_at`` does the same for one exact ``(actor,
    turn_index)`` claim (e.g. the orchestrator's SECOND admission, after the
    assigned worker committed). ``crash_before_completion`` kills the parent
    after the last child commit and before the completion commit.
    """

    log = EffectLog()
    hub.current_log = log
    hub.crash_before_admission = frozenset(crash_before_admission)
    hub.crash_before_admission_at = frozenset(crash_before_admission_at)
    hub.crash_before_completion = crash_before_completion
    provider = ScriptedTeamProvider(log=log, script=script, probe=_probe_for(hub))
    crash = frozenset(crash_actors)

    def factory(deps: ExecutionHarnessDependencies) -> RecordingHarness:
        return RecordingHarness(deps=deps, log=log, crash_actors=crash)

    agent = OrchestratorAgent(
        provider,
        hub.control,
        blueprint(hub.team),
        execution_harness_factory=factory,
    )
    try:
        decision = await agent.run_session(
            hub.session_id,
            execution_owner=owner,
            lease_ttl_seconds=lease_ttl_seconds,
        )
    except HardCrash as exc:
        return AttemptRun(log=log, decision=None, error=exc)
    except Exception as exc:
        return AttemptRun(log=log, decision=None, error=None, runtime_error=exc)
    finally:
        hub.crash_before_admission = frozenset()
        hub.crash_before_admission_at = frozenset()
        hub.crash_before_completion = False
    return AttemptRun(log=log, decision=decision, error=None)


async def run_fresh_hub(
    team: TeamSpec,
    *,
    script: dict[str, Iterable[ScriptLine]] | None = None,
    crash_actors: Iterable[str] = (),
) -> tuple[HubSession, AttemptRun]:
    hub = await open_hub_session(team)
    run = await run_attempt(
        hub,
        script=script,
        crash_actors=crash_actors,
        owner="attempt-1" if crash_actors else None,
    )
    return hub, run


def durable_summary(interaction: DurableInteraction | None) -> dict[str, Any]:
    """Compact durable before/after fingerprint for assertion messages."""

    if interaction is None:
        return {"status": None, "turns": (), "messages": (), "decisions": ()}
    return {
        "status": interaction.status.value,
        "version": interaction.version,
        "recovered_from_turn_index": interaction.recovered_from_turn_index,
        "turns": tuple(
            (turn.turn_index, turn.agent_id, turn.status.value) for turn in interaction.turns
        ),
        "messages": tuple(
            (message.turn_index, message.sender, message.content[:48], message.in_reply_to)
            for message in interaction.messages
        ),
        "decisions": tuple(
            (fact.producer_turn_index, fact.kind, fact.target_agent_id)
            for fact in interaction.decisions
        ),
        "outcome": (
            None
            if interaction.outcome is None
            else interaction.outcome.model_dump(mode="json", exclude={"recorded_at"})
        ),
    }


__all__ = [
    "HUB_RECIPES",
    "NODE_KEY",
    "ORCHESTRATOR",
    "TEAM_AUTONOMOUS",
    "TEAM_ID",
    "WORKERS",
    "WORKER_A",
    "WORKER_B",
    "AttemptRun",
    "EffectLog",
    "EffectRecord",
    "HardCrash",
    "HubSession",
    "RecordingHarness",
    "ScriptLine",
    "ScriptedTeamProvider",
    "assignment",
    "blueprint",
    "conclude",
    "default_output",
    "durable_summary",
    "gate_fn",
    "header_message_id",
    "hub_members",
    "hub_team",
    "open_hub_session",
    "run_attempt",
    "run_fresh_hub",
    "seen_message_id",
]
