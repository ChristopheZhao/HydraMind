"""S4 WP0 RED trajectories for Control-owned single-attempt SUBAGENT execution."""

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
    InMemorySessionStore,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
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
from hydramind.orchestration.agent import OrchestratorAgent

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


def _subagent_blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="s4-owner-boundary-red",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent", "tools": []},
            ),
        ),
    )


async def _make_control(
    store: InMemorySessionStore | None = None,
) -> tuple[ControlPlane, SessionService, str]:
    service = SessionService(store or InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(
        _subagent_blueprint(), orchestration=SessionOrchestration.DECLARED
    )
    return control, service, session.id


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
    assert not TEAM_MEMBER.exists()
    assert not MEMBER_STRATEGY.exists()


@pytest.mark.asyncio
async def test_s4_red_subagent_child_has_control_claim_before_provider_effect() -> None:
    """The actual SUBAGENT has one atomic Control claim before any provider work."""
    control, service, session_id = await _make_control()

    async def assert_pre_effect_claim(_role: str) -> None:
        session = await service.get_session(session_id)
        actual = session.nodes[NODE_KEY].latest_attempt()
        assert actual is not None and actual.node_spec_snapshot.role == "writer"
        assert actual.harness_id == "HydraMindExecutionHarness"
        assert actual.request_digest and actual.lease_token and actual.lease_owner
        assert actual.lease_expires_at is not None and actual.episode_receipt is None
        assert session.runtime_format == "node-execution-1"
        assert not hasattr(session, "durable_interactions")

    provider = _CallbackProvider(assert_pre_effect_claim)
    agent = OrchestratorAgent(
        provider, control, (await service.get_session(session_id)).workflow_blueprint
    )
    await agent.run_session(session_id)


@pytest.mark.asyncio
async def test_s4_child_episode_heartbeats_the_same_control_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control, service, session_id = await _make_control()
    heartbeats = []
    original = control.heartbeat_node_execution_lease

    async def record_heartbeat(
        target_session_id, execution_id, *, lease_token, ttl_seconds=300
    ):
        heartbeats.append((target_session_id, execution_id, lease_token))
        return await original(
            target_session_id,
            execution_id,
            lease_token=lease_token,
            ttl_seconds=ttl_seconds,
        )

    monkeypatch.setattr(control, "heartbeat_node_execution_lease", record_heartbeat)

    async def slow_provider(_role: str) -> None:
        await asyncio.sleep(0.06)

    agent = OrchestratorAgent(
        _CallbackProvider(slow_provider),
        control,
        (await service.get_session(session_id)).workflow_blueprint,
    )
    await agent.run_session(
        session_id, lease_ttl_seconds=1, lease_heartbeat_interval_seconds=0.01
    )
    actual = (await service.get_session(session_id)).nodes[NODE_KEY].latest_attempt()
    assert len(heartbeats) >= 2
    assert {(item[0], item[1]) for item in heartbeats} == {(session_id, actual.id)}
    assert len({item[2] for item in heartbeats}) == 1


def test_s4_raw_interaction_success_mutators_are_not_public_authority() -> None:
    forbidden = {
        "start_interaction",
        "admit_child_execution",
        "consume_child_execution_outcome",
        "record_interaction_turn",
        "record_interaction_message",
        "record_interaction_outcome",
        "complete_interaction",
        "grant_turn_lease",
        "heartbeat_turn_lease",
        "release_turn_lease",
        "recover_expired_turn_leases",
    }

    assert forbidden.isdisjoint(vars(ControlPlane))
    assert forbidden.isdisjoint(vars(SessionService))


@pytest.mark.asyncio
async def test_s4_child_heartbeat_failure_cancels_local_episode_before_more_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control, service, session_id = await _make_control()
    harness = _BlockingChildHarness()

    async def fail_heartbeat(*_: Any, **__: Any) -> None:
        raise RuntimeError("injected child heartbeat failure")

    monkeypatch.setattr(control, "heartbeat_node_execution_lease", fail_heartbeat)
    agent = OrchestratorAgent(
        _CallbackProvider(),
        control,
        (await service.get_session(session_id)).workflow_blueprint,
        execution_harness_factory=lambda _deps: harness,
    )
    with pytest.raises(RuntimeError, match="injected child heartbeat failure"):
        await agent.run_session(
            session_id, lease_ttl_seconds=1, lease_heartbeat_interval_seconds=0.01
        )
    assert harness.started.is_set() and harness.cancelled.is_set()
    actual = (await service.get_session(session_id)).nodes[NODE_KEY].latest_attempt()
    assert actual.status.value == "aborted" and actual.episode_receipt is None
