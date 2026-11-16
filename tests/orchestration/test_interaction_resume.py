"""S5b — resume a native MAS team from durable interaction state.

Done-signal (95 §F5 Phase 4): a native MAS team interrupted after some turns
complete RESUMES on a fresh attempt without replaying the whole node — the
already-completed member is NOT re-run (its tool side effect / authoritative
message is not duplicated), its authoritative message is reloaded as context for
the remaining members, and the interaction completes from durable state. The
durable interaction is keyed by (session, node) so the new attempt (new
execution_id) finds and continues the prior one. ``recovered_from_turn_index``
is set.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    BUILTIN_REQUIRED_GATE_POLICY,
    ControlPlane,
    ExecutionLeaseMode,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
    durable_interaction_id,
)
from hydramind.control.episode_contracts import ExecutionEpisodeResult
from hydramind.control.interaction_state import InteractionStatus, TurnStatus
from hydramind.control.states import SessionOrchestration
from hydramind.control.store import InMemorySessionStore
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
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.orchestration.agent import OrchestratorAgent
from hydramind.orchestration.collaboration import (
    CollaborationExecutionRequest,
    CollaborationExecutor,
)

NODE_KEY = "collaborate"


class _Crash(BaseException):
    """Hard crash (not an ``Exception``) so the executor's fail handler does NOT
    run — modelling a worker killed mid-turn / turn-lease expiry, leaving the
    durable interaction RUNNING with the prior turns recorded."""


class _Harness(ModelProvider):
    name = "resume-harness"

    def __init__(
        self,
        *,
        content_by_id: dict[str, str],
        side_effects: dict[str, int],
        crash_ids: set[str],
        seen_seed_by_id: dict[str, tuple[str, ...]],
    ) -> None:
        self._content_by_id = content_by_id
        self._side_effects = side_effects
        self._crash_ids = crash_ids
        self._seen_seed_by_id = seen_seed_by_id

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
        # role == agent id here (members declare role == id below).
        agent_id = role or "unknown"
        self._seen_seed_by_id[agent_id] = tuple(
            message.content
            for message in messages
            if message.role is MessageRole.ASSISTANT
        )
        if agent_id in self._crash_ids:
            raise _Crash("worker killed mid-turn")
        self._side_effects[agent_id] = self._side_effects.get(agent_id, 0) + 1
        return InvocationResult(
            provider_id=self.name,
            content=self._content_by_id.get(agent_id, f"done-{agent_id}"),
            stop_reason=StopReason.END_TURN,
            model_id=f"model-{agent_id}",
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


def _blueprint(*, subagent: bool = False) -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="resume-wf",
        nodes=(
            WorkflowNodeSpec(
                key=NODE_KEY,
                role="m1" if subagent else "coordinator",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent"} if subagent else {
                    "execution_mode": "team", "mas_team": _team().model_dump(mode="json"),
                },
            ),
        ),
    )


def _team(*, m2_instructions: str = "") -> TeamSpec:
    # PIPELINE so member N reads members 1..N-1 (proves context reload on resume).
    return TeamSpec(
        id="pipeline-3",
        members=(
            AgentSpec(id="m1", role="m1"),
            AgentSpec(id="m2", role="m2", instructions=m2_instructions),
            AgentSpec(id="m3", role="m3"),
        ),
        protocol={"topology": "pipeline"},
    )


async def _run(
    *,
    control: ControlPlane,
    session_id: str,
    provider: ModelProvider,
    execution_id: str,
    team: TeamSpec | None = None,
    messages: list[Message] | None = None,
) -> InvocationResult:
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=_blueprint(),
    )
    trace_id = f"trace-{execution_id}"
    execution = await control.open_node_execution(
        session_id,
        NODE_KEY,
        harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.LEASED,
        trace_id=trace_id,
    )
    await control.grant_node_execution_lease(
        session_id,
        NODE_KEY,
        execution.id,
        owner=execution_id,
        ttl_seconds=1,
    )
    executor = CollaborationExecutor(
        execution=agent._execution,
        model_hint=ModelHint.BALANCED,
        emit_trace=agent._execution.emit_trace,
        record_interaction_event=control.record_interaction_event,
    )
    request = CollaborationExecutionRequest(
        session_id=session_id,
        node_key=NODE_KEY,
        execution_id=execution.id,
        assignment_id=execution.assignment_id,
        trace_id=trace_id,
        messages=messages if messages is not None else [Message(role=MessageRole.USER, content="work")],
        system="system",
        tools=None,
        agent_role="coordinator",
        node_config={
            "execution_mode": "team",
            "mas_team": (team or _team()).model_dump(mode="json"),
        },
        harness_id=agent._execution_harness.name,
        child_harness=agent._execution_harness,
    )
    return await executor.invoke_team(request)


async def _run_subagent(
    *,
    control: ControlPlane,
    session_id: str,
    provider: ModelProvider,
    worker_id: str,
) -> ExecutionEpisodeResult:
    agent = OrchestratorAgent(
        provider=provider,
        control=control,
        workflow=_blueprint(subagent=True),
    )
    from hydramind.orchestration.agent_invocation import execution_request_payload
    session = await control.service.get_session(session_id)
    pending = await control.list_recoverable_node_executions(session_id)
    trace_id = pending[0].trace_id if pending else f"trace-{worker_id}"
    request = await agent._node_invoker.prepare_request(
        session=session, node_key=NODE_KEY, trace_id=trace_id,
    )
    if pending:
        execution = await control.resume_node_execution(
            session_id, pending[0].id, request_payload=execution_request_payload(request),
            owner=worker_id, ttl_seconds=1,
        )
        assert execution.episode_receipt is not None
        return execution.episode_receipt.result
    execution = await control.open_node_execution(
        session_id, NODE_KEY, harness_id=agent._execution_harness.name,
        lease_mode=ExecutionLeaseMode.LEASED, trace_id=trace_id,
        request_payload=execution_request_payload(request), lease_owner=worker_id,
        lease_ttl_seconds=1,
    )
    request = request.model_copy(update={"trace": request.trace.model_copy(update={
        "execution_id": execution.id,
    })})
    result = await agent._execution.invoke_subagent(
        request=request, harness=agent._execution_harness, lease_token=execution.lease_token,
    )
    await control.record_execution_receipt(
        session_id, execution.id, request_payload=execution_request_payload(request),
        trace=request.trace, result=result, lease_token=execution.lease_token,
    )
    return result


@pytest.mark.asyncio
async def test_team_resumes_from_durable_state_without_replaying_node() -> None:
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    session_id = session.id
    interaction_id = durable_interaction_id(session_id, NODE_KEY, (await service.get_session(session_id)).nodes[NODE_KEY].assignment_id)

    side_effects: dict[str, int] = {}
    seen_seed: dict[str, tuple[str, ...]] = {}

    # --- Attempt 1: m1 completes, then m2 crashes the worker (hard) ----------
    crash_harness = _Harness(
        content_by_id={"m1": "m1-output", "m2": "m2-output", "m3": "m3-output"},
        side_effects=side_effects,
        crash_ids={"m2"},
        seen_seed_by_id=seen_seed,
    )
    with pytest.raises(_Crash):
        await _run(
            control=control,
            session_id=session_id,
            provider=crash_harness,
            execution_id="exec-1",
        )

    # m1 ran exactly once and its turn/message are durably recorded; the
    # interaction is still RUNNING (the hard crash skipped the fail handler).
    assert side_effects == {"m1": 1}
    mid = await control.get_durable_interaction(session_id, interaction_id)
    assert mid is not None
    assert mid.status is InteractionStatus.RUNNING
    assert [t.turn_index for t in mid.turns] == [0, 1]
    assert mid.turns[0].agent_id == "m1"
    assert mid.turns[0].status is TurnStatus.COMPLETED
    assert mid.turns[1].agent_id == "m2"
    assert mid.turns[1].status is TurnStatus.PENDING
    assert mid.turns[1].turn_lease_token is not None
    assert mid.messages[0].content == "m1-output"

    # --- Attempt 2 (fresh execution_id): RESUME ------------------------------
    await service.recover_expired_turn_leases(
        session_id,
        as_of=datetime.now(UTC) + timedelta(seconds=180),
    )
    await service.recover_expired_node_executions(
        session_id,
        as_of=datetime.now(UTC) + timedelta(seconds=180),
    )
    seen_seed.clear()
    resume_harness = _Harness(
        content_by_id={"m1": "m1-output", "m2": "m2-output", "m3": "m3-output"},
        side_effects=side_effects,
        crash_ids=set(),  # no crash this time
        seen_seed_by_id=seen_seed,
    )
    await _run(
        control=control,
        session_id=session_id,
        provider=resume_harness,
        execution_id="exec-2",  # new attempt, new execution id
    )

    # m1 was NOT re-run on resume (side effect still 1); m2 and m3 ran once.
    assert side_effects == {"m1": 1, "m2": 1, "m3": 1}

    # m1 was not spawned at all on the resume attempt (no seed recorded for it);
    # m2 saw m1's authoritative message reloaded as PIPELINE context.
    assert "m1" not in seen_seed
    assert "m1-output" in seen_seed["m2"]
    # m3 saw both prior messages (m1 reloaded + m2 fresh).
    assert "m1-output" in seen_seed["m3"]
    assert "m2-output" in seen_seed["m3"]

    final = await control.get_durable_interaction(session_id, interaction_id)
    assert final is not None
    # Completed from durable state, all three turns present exactly once.
    assert final.status is InteractionStatus.COMPLETED
    assert [t.turn_index for t in final.turns] == [0, 1, 2]
    assert [t.agent_id for t in final.turns] == ["m1", "m2", "m3"]
    assert all(t.status is TurnStatus.COMPLETED for t in final.turns)
    # m1's authoritative message is not duplicated.
    m1_messages = [m for m in final.messages if m.sender == "m1"]
    assert len(m1_messages) == 1
    assert m1_messages[0].content == "m1-output"
    # The recovery marker is set: resumed after 1 completed turn.
    assert final.recovered_from_turn_index == 1


@pytest.mark.asyncio
async def test_recovered_turn_rejects_changed_child_request_without_side_effect() -> None:
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    session_id = session.id
    interaction_id = durable_interaction_id(session_id, NODE_KEY, (await service.get_session(session_id)).nodes[NODE_KEY].assignment_id)
    side_effects: dict[str, int] = {}

    with pytest.raises(_Crash):
        await _run(
            control=control,
            session_id=session_id,
            provider=_Harness(
                content_by_id={"m1": "m1-output"},
                side_effects=side_effects,
                crash_ids={"m2"},
                seen_seed_by_id={},
            ),
            execution_id="exec-1",
        )

    future = datetime.now(UTC) + timedelta(seconds=180)
    await service.recover_expired_turn_leases(session_id, as_of=future)
    await service.recover_expired_node_executions(session_id, as_of=future)
    recovered = await control.get_durable_interaction(session_id, interaction_id)
    assert recovered is not None
    recovered_turn = recovered.turn_by_index(1)
    assert recovered_turn is not None

    before_config = (await service.get_session(session_id)).workflow_blueprint.node_spec(NODE_KEY).config
    rejected_seeds = {}
    with pytest.raises(RuntimeError, match="request_digest"):
        await _run(
            control=control,
            session_id=session_id,
            provider=_Harness(
                content_by_id={},
                side_effects=side_effects,
                crash_ids=set(),
                seen_seed_by_id=rejected_seeds,
            ),
            execution_id="exec-2",
            messages=[Message(role=MessageRole.USER, content="changed dynamic input after recovery")],
        )

    assert side_effects == {"m1": 1}
    assert rejected_seeds == {}
    assert (await service.get_session(session_id)).workflow_blueprint.node_spec(NODE_KEY).config == before_config
    rejected = await control.get_durable_interaction(session_id, interaction_id)
    assert rejected is not None
    assert rejected.turn_by_index(1) == recovered_turn


@pytest.mark.asyncio
async def test_no_resumable_interaction_starts_fresh() -> None:
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    session_id = session.id
    interaction_id = durable_interaction_id(session_id, NODE_KEY, (await service.get_session(session_id)).nodes[NODE_KEY].assignment_id)

    side_effects: dict[str, int] = {}
    harness = _Harness(
        content_by_id={},
        side_effects=side_effects,
        crash_ids=set(),
        seen_seed_by_id={},
    )
    await _run(
        control=control,
        session_id=session_id,
        provider=harness,
        execution_id="exec-1",
    )
    interaction = await control.get_durable_interaction(session_id, interaction_id)
    assert interaction is not None
    assert interaction.status is InteractionStatus.COMPLETED
    # Fresh start: no recovery marker, all members ran once.
    assert interaction.recovered_from_turn_index is None
    assert side_effects == {"m1": 1, "m2": 1, "m3": 1}


@pytest.mark.asyncio
async def test_fresh_parent_reuses_all_committed_children_after_outer_commit_crash() -> None:
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(_blueprint(), orchestration=SessionOrchestration.DECLARED)
    side_effects: dict[str, int] = {}

    await _run(
        control=control,
        session_id=session.id,
        provider=_Harness(
            content_by_id={"m1": "m1-output", "m2": "m2-output", "m3": "m3-output"},
            side_effects=side_effects,
            crash_ids=set(),
            seen_seed_by_id={},
        ),
        execution_id="exec-before-outer-commit-crash",
    )
    assert side_effects == {"m1": 1, "m2": 1, "m3": 1}

    await service.recover_expired_node_executions(
        session.id,
        as_of=datetime.now(UTC) + timedelta(seconds=180),
    )
    await _run(
        control=control,
        session_id=session.id,
        provider=_Harness(
            content_by_id={},
            side_effects=side_effects,
            crash_ids=set(),
            seen_seed_by_id={},
        ),
        execution_id="exec-after-outer-commit-crash",
    )

    assert side_effects == {"m1": 1, "m2": 1, "m3": 1}


@pytest.mark.asyncio
async def test_fresh_parent_reuses_committed_subagent_after_outer_commit_crash() -> None:
    service = SessionService(InMemorySessionStore())
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            (),
            profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    session = await service.create_session(_blueprint(subagent=True), orchestration=SessionOrchestration.DECLARED)
    side_effects: dict[str, int] = {}

    await _run_subagent(
        control=control,
        session_id=session.id,
        provider=_Harness(
            content_by_id={"m1": "subagent-output"},
            side_effects=side_effects,
            crash_ids=set(),
            seen_seed_by_id={},
        ),
        worker_id="subagent-before-outer-commit-crash",
    )
    assert side_effects == {"m1": 1}

    await service.recover_expired_node_executions(
        session.id,
        as_of=datetime.now(UTC) + timedelta(seconds=180),
    )
    result = await _run_subagent(
        control=control,
        session_id=session.id,
        provider=_Harness(
            content_by_id={},
            side_effects=side_effects,
            crash_ids=set(),
            seen_seed_by_id={},
        ),
        worker_id="subagent-after-outer-commit-crash",
    )

    assert result.invocation.content == "subagent-output"
    assert side_effects == {"m1": 1}
