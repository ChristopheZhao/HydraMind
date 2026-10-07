"""S4 WP0 RED trajectories for Control-owned native MAS child execution."""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    ExecutionLeaseMode,
    InMemorySessionStore,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.interaction_state import (
    InteractionStatus,
    TurnStatus,
    durable_interaction_id,
)
from hydramind.control.models import RuntimeSession
from hydramind.control.states import SessionOrchestration
from hydramind.gating import GateRegistry
from hydramind.harness import (
    InvocationResult,
    Message,
    ModelHint,
    StopReason,
    ToolSpec,
)
from hydramind.harness.provider import ModelProvider
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.orchestration.agent_context import AgentPromptContextBuilder
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.agent_invocation import AgentNodeInvoker
from hydramind.orchestration.agent_tools import AgentToolLoop
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
    CollaborationExecutor,
)
from hydramind.orchestration.execution_harness import (
    HydraMindExecutionHarness,
    ProviderExecutionHarnessRuntime,
    SubagentSpawnRequest,
)
from hydramind.orchestration.prompts import PromptLibrary
from hydramind.orchestration.subagent_spawn import SubagentSpawner

ROOT = Path(__file__).resolve().parents[2]
SUBAGENT_SPAWN = ROOT / "src" / "hydramind" / "orchestration" / "subagent_spawn.py"
TEAM_MEMBER = ROOT / "src" / "hydramind" / "orchestration" / "collaboration_member.py"
MEMBER_STRATEGY = (
    ROOT
    / "src"
    / "hydramind"
    / "orchestration"
    / "collaboration_member_strategy.py"
)
NODE_KEY = "collaborate"
ProviderCallback = Callable[[str], Awaitable[None]]


class _CallbackProvider(ModelProvider):
    name = "s4-red-provider"

    def __init__(self, callback: ProviderCallback | None = None) -> None:
        self._callback = callback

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
        del messages, tools, system, model_hint, max_tokens
        role_value = role or "unknown"
        if self._callback is not None:
            await self._callback(role_value)
        return InvocationResult(
            provider_id=self.name,
            content=f"done-{role_value}",
            stop_reason=StopReason.END_TURN,
            model_id=f"model-{role_value}",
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


class _BlockingChildHarness:
    name = "HydraMindExecutionHarness"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def run_episode(self, _request: Any) -> Any:
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.cancelled.set()


def _blueprint(team: TeamSpec | None = None) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="s4-owner-boundary-red",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role="coordinator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={} if team is None else {
                    "execution_mode": "team", "mas_team": team.model_dump(mode="json"),
                },
            ),
        ),
    )


def _team(*, team_id: str = "s4-team") -> TeamSpec:
    return TeamSpec(
        id=team_id,
        members=(AgentSpec(id="writer", role="writer"),),
        protocol={"topology": "pipeline"},
    )


async def _make_control(
    store: InMemorySessionStore | None = None,
    *, team: TeamSpec | None = None,
) -> tuple[ControlPlane, SessionService, str]:
    service = SessionService(store or InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(_blueprint(team), orchestration=SessionOrchestration.DECLARED)
    return control, service, session.id


async def _run_team(
    *,
    control: ControlPlane,
    session_id: str,
    provider: ModelProvider,
    team: TeamSpec | None = None,
) -> InvocationResult:
    async def emit_trace(*_: Any, **__: Any) -> None:
        return None

    parent = await control.open_node_execution(
        session_id,
        NODE_KEY,
        harness_id="HydraMindExecutionHarness",
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-s4-red",
    )
    runtime = AgentExecutionRuntime(
        provider=provider,
        subagent_spawner=SubagentSpawner.from_runtime(
            ProviderExecutionHarnessRuntime(provider)
        ),
        control=control,
        emitter=None,
        model_hint=ModelHint.BALANCED,
    )
    tool_loop = AgentToolLoop(
        control=control,
        tool_runner=None,
        emit_trace=runtime.emit_trace,
        invoke_model=runtime.invoke_model,
        max_tool_rounds=2,
    )
    executor = CollaborationExecutor(
        execution=runtime,
        model_hint=ModelHint.BALANCED,
        emit_trace=emit_trace,
    )
    node_invoker = AgentNodeInvoker(
        execution=runtime,
        context_builder=AgentPromptContextBuilder(
            workflow=_blueprint(),
            prompts=PromptLibrary(),
        ),
        tool_provider=None,
        tool_loop=tool_loop,
        collaboration=executor,
        report_builder=None,
        verifier_runner=None,
    )
    harness = HydraMindExecutionHarness(node_invoker=node_invoker)
    resolved_team = team or _team()
    return await executor.invoke_team(
        CollaborationExecutionRequest(
            session_id=session_id,
            node_key=NODE_KEY,
            execution_id=parent.id,
            trace_id="trace-s4-red",
            messages=[Message(role="user", content="work")],
            system="system",
            tools=None,
            agent_role="coordinator",
            node_config={"mas_team": resolved_team.model_dump(mode="json")},
            harness_id="HydraMindExecutionHarness",
            child_harness=harness,
        )
    )


def test_s4_red_spawn_act_does_not_own_a_provider_execution_loop() -> None:
    """Spawn may instantiate, but the child must execute through a Harness."""

    tree = ast.parse(SUBAGENT_SPAWN.read_text(encoding="utf-8"))
    class_names = {
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
    }
    provider_complete_calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "complete"
    ]

    assert "_ProviderSubagentHandle" not in class_names
    assert provider_complete_calls == []


def test_s4_team_member_uses_child_harness_without_private_model_loop() -> None:
    """TEAM coordination delegates execution through the shared child seam."""

    tree = ast.parse(TEAM_MEMBER.read_text(encoding="utf-8"))
    called_attributes = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
    ]

    assert "invoke_child_episode" in called_attributes
    assert "complete" not in called_attributes
    assert not MEMBER_STRATEGY.exists()


@pytest.mark.asyncio
async def test_s4_red_team_child_has_control_claim_before_provider_effect() -> None:
    """Delegation/attempt/turn/lease must exist before the first child model call."""

    control, _service, session_id = await _make_control(team=_team())

    async def assert_pre_effect_claim(_role: str) -> None:
        interaction = await control.get_durable_interaction(
            session_id,
            durable_interaction_id(session_id, NODE_KEY),
        )
        assert interaction is not None
        turn = interaction.turn_by_index(0)
        assert turn is not None
        assert turn.status is TurnStatus.PENDING
        assert turn.turn_lease_token is not None
        assert turn.turn_lease_owner is not None
        assert turn.turn_lease_expires_at is not None

    await _run_team(
        control=control,
        session_id=session_id,
        provider=_CallbackProvider(assert_pre_effect_claim),
    )


@pytest.mark.asyncio
async def test_s4_red_subagent_child_has_control_claim_before_provider_effect() -> None:
    """The SUBAGENT entry must admit the same child facts before spawn/effect."""

    control, _service, session_id = await _make_control()

    async def assert_pre_effect_claim(_role: str) -> None:
        interaction = await control.get_durable_interaction(
            session_id,
            durable_interaction_id(session_id, NODE_KEY),
        )
        assert interaction is not None
        assert interaction.interaction_kind == "subagent"
        turn = interaction.turn_by_index(0)
        assert turn is not None
        assert turn.status is TurnStatus.PENDING
        assert turn.parent_execution_id is not None
        assert turn.harness_id == "HydraMindExecutionHarness"
        assert turn.request_digest
        assert turn.turn_lease_token is not None
        assert turn.turn_lease_owner == parent.id

    provider = _CallbackProvider(assert_pre_effect_claim)
    runtime = AgentExecutionRuntime(
        provider=provider,
        subagent_spawner=SubagentSpawner.from_runtime(
            ProviderExecutionHarnessRuntime(provider)
        ),
        control=control,
        emitter=None,
        model_hint=ModelHint.BALANCED,
    )
    tool_loop = AgentToolLoop(
        control=control,
        tool_runner=None,
        emit_trace=runtime.emit_trace,
        invoke_model=runtime.invoke_model,
        max_tool_rounds=2,
    )
    collaboration = CollaborationExecutor(
        execution=runtime,
        model_hint=ModelHint.BALANCED,
        emit_trace=runtime.emit_trace,
    )
    harness = HydraMindExecutionHarness(
        node_invoker=AgentNodeInvoker(
            execution=runtime,
            context_builder=AgentPromptContextBuilder(
                workflow=_blueprint(),
                prompts=PromptLibrary(),
            ),
            tool_provider=None,
            tool_loop=tool_loop,
            collaboration=collaboration,
            report_builder=None,
            verifier_runner=None,
        )
    )
    parent = await control.open_node_execution(
        session_id,
        NODE_KEY,
        harness_id=harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-s4-subagent-red",
    )
    await runtime.invoke_subagent(
        session_id=session_id,
        node_key=NODE_KEY,
        execution_id=parent.id,
        trace_id="trace-s4-subagent-red",
        messages=[Message(role="user", content="work")],
        system="system",
        tools=None,
        role="writer",
        harness_id="HydraMindExecutionHarness",
        node_config={"execution_mode": "subagent"},
        child_harness=harness,
    )


@pytest.mark.asyncio
async def test_s4_red_conflicting_interaction_identity_is_zero_pollution() -> None:
    """Same coordination identity with different bindings must fail closed."""

    # WP4d (G-02): the "team" interaction needs a team node its labels restate.
    control, service, session_id = await _make_control(team=_team(team_id="team-a"))
    interaction_id = durable_interaction_id(session_id, NODE_KEY)
    await control.start_interaction(
        session_id,
        interaction_id=interaction_id,
        node_key=NODE_KEY,
        execution_id="exec-a",
        team_id="team-a",
        protocol_mode="team",
        topology="pipeline",
        member_ids=("writer",),
    )
    before = (await service.get_session(session_id)).model_dump(mode="json")

    with pytest.raises(RuntimeError):
        await control.start_interaction(
            session_id,
            interaction_id=interaction_id,
            node_key=NODE_KEY,
            execution_id="exec-b",
            team_id="team-b",
            protocol_mode="team",
            topology="broadcast",
            member_ids=("reviewer",),
        )

    after = (await service.get_session(session_id)).model_dump(mode="json")
    assert after == before


@pytest.mark.asyncio
async def test_admission_conflict_at_the_first_claim_propagates_unmasked() -> None:
    """WP4d item 5: a rejection before the aggregate exists is the error the caller sees.

    The executor labels every team turn ``interaction_kind="team"``; here the
    admitted node is a plain node, so Control fixes ``subagent`` and rejects the
    first claim before any write (G-02). The executor's failure path must not
    mask that conflict with a ``KeyError`` from failing a never-started
    interaction, and no durable interaction may appear.
    """

    control, service, session_id = await _make_control()  # plain node, no mas_team

    with pytest.raises(RuntimeError, match="interaction kind label 'team' conflicts") as raised:
        await _run_team(control=control, session_id=session_id, provider=_CallbackProvider())

    assert not isinstance(raised.value, KeyError)
    assert raised.value.__context__ is None or not isinstance(raised.value.__context__, KeyError)
    stored = await service.get_session(session_id)
    assert stored.durable_interactions == {}


@pytest.mark.asyncio
async def test_s4_red_completed_turn_cannot_split_from_authoritative_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed child commit cannot persist COMPLETED without its message/outcome."""

    store = InMemorySessionStore()
    control, service, session_id = await _make_control(store, team=_team())
    original_put = store.put
    failed = False

    async def fail_message_put(session: RuntimeSession) -> None:
        nonlocal failed
        interaction = session.durable_interactions.get(
            durable_interaction_id(session_id, NODE_KEY)
        )
        if not failed and interaction is not None and interaction.messages:
            failed = True
            raise RuntimeError("injected child message commit failure")
        await original_put(session)

    monkeypatch.setattr(store, "put", fail_message_put)
    with pytest.raises(RuntimeError, match="injected child message commit failure"):
        await _run_team(
            control=control,
            session_id=session_id,
            provider=_CallbackProvider(),
        )

    stored = await service.get_session(session_id)
    interaction = stored.durable_interactions[
        durable_interaction_id(session_id, NODE_KEY)
    ]
    completed_without_message = any(
        turn.status is TurnStatus.COMPLETED
        and not any(message.turn_index == turn.turn_index for message in interaction.messages)
        for turn in interaction.turns
    )
    assert not completed_without_message


@pytest.mark.asyncio
async def test_s4_red_cancel_rejects_late_child_success() -> None:
    """Cancellation must close child admission and late completion."""

    control, service, session_id = await _make_control(team=_team())
    await service.mark_session_running(session_id)

    async def cancel_during_effect(_role: str) -> None:
        await service.cancel_session(session_id)

    with pytest.raises(RuntimeError, match="cannot commit while session is cancelled"):
        await _run_team(
            control=control,
            session_id=session_id,
            provider=_CallbackProvider(cancel_during_effect),
        )

    stored = await service.get_session(session_id)
    interaction = stored.durable_interactions[
        durable_interaction_id(session_id, NODE_KEY)
    ]
    assert interaction.status is not InteractionStatus.COMPLETED
    assert all(turn.status is not TurnStatus.COMPLETED for turn in interaction.turns)
    assert all(turn.turn_lease_token is None for turn in interaction.turns)
    assert all(turn.turn_lease_owner is None for turn in interaction.turns)
    assert all(turn.turn_lease_expires_at is None for turn in interaction.turns)


@pytest.mark.asyncio
async def test_s4_child_episode_heartbeats_the_same_control_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control, _service, session_id = await _make_control()
    heartbeats: list[tuple[str, int, str]] = []
    original = control.heartbeat_turn_lease

    async def record_heartbeat(
        target_session_id: str,
        *,
        interaction_id: str,
        turn_index: int,
        lease_token: str,
        ttl_seconds: int = 120,
    ):
        heartbeats.append((interaction_id, turn_index, lease_token))
        return await original(
            target_session_id,
            interaction_id=interaction_id,
            turn_index=turn_index,
            lease_token=lease_token,
            ttl_seconds=ttl_seconds,
        )

    monkeypatch.setattr(control, "heartbeat_turn_lease", record_heartbeat)

    async def slow_provider(_role: str) -> None:
        await asyncio.sleep(0.06)

    provider = _CallbackProvider(slow_provider)
    runtime = AgentExecutionRuntime(
        provider=provider,
        subagent_spawner=SubagentSpawner.from_runtime(
            ProviderExecutionHarnessRuntime(provider)
        ),
        control=control,
        emitter=None,
        model_hint=ModelHint.BALANCED,
        child_lease_ttl_seconds=1,
        child_lease_heartbeat_interval_seconds=0.01,
    )
    tool_loop = AgentToolLoop(
        control=control,
        tool_runner=None,
        emit_trace=runtime.emit_trace,
        invoke_model=runtime.invoke_model,
        max_tool_rounds=2,
    )
    executor = CollaborationExecutor(
        execution=runtime,
        model_hint=ModelHint.BALANCED,
        emit_trace=runtime.emit_trace,
    )
    harness = HydraMindExecutionHarness(
        node_invoker=AgentNodeInvoker(
            execution=runtime,
            context_builder=AgentPromptContextBuilder(
                workflow=_blueprint(),
                prompts=PromptLibrary(),
            ),
            tool_provider=None,
            tool_loop=tool_loop,
            collaboration=executor,
            report_builder=None,
            verifier_runner=None,
        )
    )
    parent = await control.open_node_execution(
        session_id,
        NODE_KEY,
        harness_id=harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-heartbeat",
    )

    await runtime.invoke_subagent(
        session_id=session_id,
        node_key=NODE_KEY,
        execution_id=parent.id,
        trace_id="trace-heartbeat",
        messages=[Message(role="user", content="work")],
        system="system",
        tools=None,
        role="writer",
        harness_id=harness.name,
        node_config={"execution_mode": "subagent"},
        child_harness=harness,
    )

    assert len(heartbeats) >= 2
    assert {item[:2] for item in heartbeats} == {
        (durable_interaction_id(session_id, NODE_KEY), 0)
    }


def test_s4_raw_interaction_success_mutators_are_not_public_authority() -> None:
    forbidden = {
        "record_interaction_turn",
        "record_interaction_message",
        "record_interaction_outcome",
        "complete_interaction",
        "release_turn_lease",
    }

    assert forbidden.isdisjoint(vars(ControlPlane))
    assert forbidden.isdisjoint(vars(SessionService))


@pytest.mark.asyncio
async def test_s4_child_heartbeat_failure_cancels_local_episode_before_more_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control, _service, session_id = await _make_control()
    provider = _CallbackProvider()
    runtime = AgentExecutionRuntime(
        provider=provider,
        subagent_spawner=SubagentSpawner.from_runtime(
            ProviderExecutionHarnessRuntime(provider)
        ),
        control=control,
        emitter=None,
        model_hint=ModelHint.BALANCED,
        child_lease_ttl_seconds=1,
        child_lease_heartbeat_interval_seconds=0.01,
    )
    harness = _BlockingChildHarness()
    parent = await control.open_node_execution(
        session_id,
        NODE_KEY,
        harness_id=harness.name,
        lease_mode=ExecutionLeaseMode.NO_LEASE,
        trace_id="trace-heartbeat-failure",
    )

    async def fail_heartbeat(*_: Any, **__: Any) -> None:
        raise RuntimeError("injected child heartbeat failure")

    monkeypatch.setattr(control, "heartbeat_turn_lease", fail_heartbeat)

    with pytest.raises(RuntimeError, match="injected child heartbeat failure"):
        await runtime.invoke_child_episode(
            session_id=session_id,
            node_key=NODE_KEY,
            parent_execution_id=parent.id,
            node_config={"execution_mode": "subagent"},
            interaction_id=durable_interaction_id(session_id, NODE_KEY),
            interaction_kind="subagent",
            turn_index=0,
            actor_id="writer",
            spawn_request=SubagentSpawnRequest(
                role="writer",
                instructions="work",
            ),
            child_trace_id="trace-heartbeat-failure:child:0:writer",
            child_harness=harness,  # type: ignore[arg-type]
        )

    assert harness.started.is_set()
    assert harness.cancelled.is_set()
