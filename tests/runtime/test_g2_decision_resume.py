"""G2: a decision is re-enqueued and the session continues (ADR-0015 D3).

Covers worker re-entry idempotence (negatives 10, 11), the end-to-end path
stop -> submit -> re-enqueue -> another worker continues, and the CLI.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

import hydramind.cli_decisions as cli_decisions
import hydramind.orchestration.goal_repair_runtime as goal_repair_runtime
from hydramind import cli
from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    CheckStatus,
    ControlPlane,
    ExecutionEpisodeOutcome,
    GateEvaluatorResult,
    GatePolicyMode,
    GateRoute,
    HumanDecision,
    InMemorySessionStore,
    NodeGatePolicy,
    NodeResolution,
    NodeState,
    OrchestratorDecisionTrigger,
    RuntimeDecisionKind,
    RuntimeSession,
    SessionOrchestration,
    SessionService,
    SessionStatus,
    SqliteSessionStore,
    TaskContract,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.gating import GateContract, GateRegistry
from hydramind.orchestration import (
    ExecutionPlan,
    GoalDrivenOrchestratorAgent,
    GoalSpec,
    OrchestratorAgent,
    PlanDelta,
    PlanTaskSpec,
    TaskContractVerifierRunner,
)
from hydramind.queue import InMemoryQueueAdapter
from hydramind.runtime_worker import QueueExecutionHost, WorkerDeliveryAction
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import GOAL_BUDGET, goal_session_service, verifier_gate_fn
from tests.orchestration.test_goal_repair_runtime import _autonomous_session_with_gate


class _FirstAttemptFact:
    """Reports ``status`` on the first attempt of ``work``; later attempts pass."""

    def __init__(self, status: CheckStatus) -> None:
        self.contract = GateContract(ref="g2.first-attempt")
        self.name = "first_attempt_check"
        self._status = status

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session, outcome
        first = node.key == "work" and len(node.attempts) <= 1
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=self.contract.category,
            status=self._status if first else CheckStatus.PASSED,
            reason_code="first_attempt" if first else "passed",
        )


def _registry(status: CheckStatus) -> GateRegistry:
    return GateRegistry((_FirstAttemptFact(status),), profile_ref="g2.resume-profile")


def _workflow(registry: GateRegistry) -> WorkflowBlueprint:
    policy = NodeGatePolicy(
        mode=GatePolicyMode.REQUIRED,
        profile_ref=registry.profile.ref,
        profile_version=registry.profile.version,
        profile_digest=registry.profile.digest,
    )
    return WorkflowBlueprint(
        name="g2-resume",
        nodes=(
            WorkflowNodeSpec(key="work", role="writer", gate_policy=policy),
            WorkflowNodeSpec(
                key="finish",
                role="finisher",
                requires=("work",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
            ),
        ),
    )


def _agent(
    store: object, registry: GateRegistry, turns: list[str]
) -> tuple[OrchestratorAgent, ControlPlane]:
    control = ControlPlane(SessionService(store), gate_fn=registry.to_gate_fn())  # type: ignore[arg-type]
    agent = OrchestratorAgent(
        provider=MockProvider(scripted=[ScriptedTurn(content=item) for item in turns]),
        control=control,
        workflow=_workflow(registry),
    )
    return agent, control


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [CheckStatus.UNVERIFIABLE, CheckStatus.FAILED])
async def test_redelivered_waiting_session_is_acked_as_still_waiting(
    status: CheckStatus,
) -> None:
    # Negative 11: an undecided R2/R4 stop redelivered is ACK + AWAIT_GATE.
    store = InMemorySessionStore()
    registry = _registry(status)
    agent, _control = _agent(store, registry, ['{"draft": 1}'])
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    queue = InMemoryQueueAdapter(max_delivery_attempts=1)
    host = QueueExecutionHost(queue=queue, orchestrator=agent)
    await queue.enqueue(session.id)
    first = await host.run_once(timeout=0)
    halted = await store.get(session.id)
    assert halted is not None and first.decision_kind == "await_gate"

    await queue.enqueue(session.id)
    again = await host.run_once(timeout=0)

    after = await store.get(session.id)
    assert after is not None
    assert again.delivery_action is WorkerDeliveryAction.ACK
    assert again.decision_kind == RuntimeDecisionKind.AWAIT_GATE.value
    assert after.version == halted.version
    assert after.status is SessionStatus.WAITING_GATE
    assert await queue.dead_letters() == ()
    assert await queue.pending() == 0


@pytest.mark.asyncio
async def test_persisted_r3_stop_goes_to_the_orchestrator_on_worker_reentry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Negative 10: a crash after the gate commit and before decide leaves a
    # durable R3 stop; the next worker entry hands it to the orchestrator.
    service = goal_session_service()
    agent = GoalDrivenOrchestratorAgent(
        **GOAL_BUDGET,  # type: ignore[arg-type]
        provider=MockProvider(scripted=[ScriptedTurn(content='{"done": true}')]),
        control=ControlPlane(service, gate_fn=verifier_gate_fn()),
        planner=_FailOnAcceptanceFailure(),
        verifier_runner=TaskContractVerifierRunner(tmp_path),
    )
    session = await agent.start_goal(
        GoalSpec(
            objective="missing report",
            suggested_tasks=(
                PlanTaskSpec(
                    key="work",
                    role="writer",
                    contract=TaskContract(expected_artifacts=("reports/missing.txt",)),
                ),
            ),
        )
    )
    decide = goal_repair_runtime.GoalDecisionRuntime.decide

    async def crash(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("worker crashed before decide")

    monkeypatch.setattr(goal_repair_runtime.GoalDecisionRuntime, "decide", crash)
    queue = InMemoryQueueAdapter()
    host = QueueExecutionHost(queue=queue, orchestrator=agent)
    await queue.enqueue(session.id)
    crashed = await host.run_once(timeout=0)
    assert crashed.delivery_action is not WorkerDeliveryAction.ACK
    stopped = await service.get_session(session.id)
    assert stopped.status is SessionStatus.WAITING_GATE
    assert [fact.round for fact in stopped.decisions] == [1]

    monkeypatch.setattr(goal_repair_runtime.GoalDecisionRuntime, "decide", decide)
    reentered = await host.run_once(timeout=0)

    stored = await service.get_session(session.id)
    assert reentered.delivery_action is WorkerDeliveryAction.ACK
    assert stored.status is SessionStatus.FAILED
    fact = stored.decisions[-1]
    assert fact.trigger is OrchestratorDecisionTrigger.ACCEPTANCE_FAILED
    assert fact.route is GateRoute.DELIVERY_FAILED_AUTONOMOUS
    assert fact.resolution is NodeResolution.FAIL_SESSION


class _FailOnAcceptanceFailure:
    """Orchestrator double: fails the session on a failed delivery check."""

    async def initial_plan(self, goal: GoalSpec) -> ExecutionPlan:
        return ExecutionPlan(name="g2-r3", goal=goal, tasks=tuple(goal.suggested_tasks))

    async def revise_plan(self, *_args: object, **_kwargs: object) -> PlanDelta:
        return PlanDelta(rationale="give up", resolution=NodeResolution.FAIL_SESSION)


@pytest.mark.asyncio
async def test_submitted_decision_is_reenqueued_and_another_worker_continues(
    tmp_path: Path,
) -> None:
    # Done 6: stop -> submit (separate process role) -> re-enqueue -> a fresh
    # runtime consumes and completes; the submitter never runs the session.
    store_path = tmp_path / "sessions.sqlite"
    registry = _registry(CheckStatus.UNVERIFIABLE)
    queue = InMemoryQueueAdapter()
    agent_a, _ = _agent(SqliteSessionStore(store_path), registry, ['{"draft": 1}'])
    session = await agent_a.start_session(orchestration=SessionOrchestration.DECLARED)
    await queue.enqueue(session.id)
    halted = await QueueExecutionHost(queue=queue, orchestrator=agent_a).run_once(timeout=0)
    assert halted.decision_kind == "await_gate"
    assert await queue.pending() == 0

    submitter = ControlPlane(SessionService(SqliteSessionStore(store_path)))
    [stop] = await submitter.pending_stops(session.id)
    assert stop.gate is not None and stop.gate_route is GateRoute.UNVERIFIABLE
    submitted = await cli_decisions.submit_and_enqueue(
        submitter,
        session.id,
        HumanDecision(gate_id=stop.gate.id, resolution=NodeResolution.REDO, actor="operator"),
        queue,
    )
    assert submitted.message is not None
    assert await queue.pending() == 1

    agent_b, _ = _agent(
        SqliteSessionStore(store_path), registry, ['{"draft": 2}', '{"finished": true}']
    )
    resumed = await QueueExecutionHost(queue=queue, orchestrator=agent_b).run_once(timeout=0)

    final = await SqliteSessionStore(store_path).get(session.id)
    assert final is not None
    assert resumed.decision_kind == "complete"
    assert final.status is SessionStatus.COMPLETED
    assert [attempt.output for attempt in final.nodes["work"].attempts][-1] == {"draft": 2}
    assert final.nodes["finish"].status.value == "completed"
    assert [(fact.actor, fact.resolution) for fact in final.decisions] == [
        ("operator", NodeResolution.REDO)
    ]


# ---- CLI ----------------------------------------------------------------------


async def _sqlite_stop_async(store_path: Path, status: CheckStatus) -> tuple[str, str]:
    agent, _control = _agent(SqliteSessionStore(store_path), _registry(status), ['{"draft": 1}'])
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    halted = await agent.run_session(session.id)
    assert halted.gate is not None
    return session.id, halted.gate.id


def _sqlite_stop(store_path: Path, status: CheckStatus) -> tuple[str, str]:
    return asyncio.run(_sqlite_stop_async(store_path, status))


def _stored(store_path: Path, session_id: str) -> RuntimeSession:
    session = asyncio.run(SqliteSessionStore(store_path).get(session_id))
    assert session is not None
    return session


def _cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(["decision", *argv])
    payload: dict[str, Any] = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    return code, payload


@pytest.fixture
def fake_queue(monkeypatch: pytest.MonkeyPatch) -> InMemoryQueueAdapter:
    queue = InMemoryQueueAdapter()

    async def keep_open() -> None:
        return None

    monkeypatch.setattr(queue, "close", keep_open)
    monkeypatch.setattr(cli_decisions, "build_cli_queue_adapter", lambda _args: queue)
    return queue


def _pending(queue: InMemoryQueueAdapter) -> int:
    return asyncio.run(queue.pending())


_QUEUE_ARGS = ("--queue", "redis", "--queue-redis-url", "redis://fake")


def test_cli_list_shows_human_stop_and_allowed_dispositions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store_path = tmp_path / "s.sqlite"
    session_id, gate_id = _sqlite_stop(store_path, CheckStatus.FAILED)

    code, payload = _cli(capsys, "list", "--store-path", str(store_path))

    assert code == 0
    assert payload["stops"] == [
        {
            "session_id": session_id,
            "node_key": "work",
            "gate_id": gate_id,
            "route": "delivery_failed_declared",
            "awaiting": "human",
            "facts": [
                {
                    "check_id": "first_attempt_check",
                    "category": "delivery",
                    "status": "failed",
                    "reason_code": "first_attempt",
                }
            ],
            "human_resolutions": ["redo", "accept", "fail_session"],
            "accept_must_name": ["first_attempt_check"],
        }
    ]


@pytest.mark.asyncio
async def test_list_marks_an_r3_stop_as_awaiting_the_orchestrator() -> None:
    store = InMemorySessionStore()
    control, session_id, gate = await _autonomous_session_with_gate(store=store)

    [stop] = await cli_decisions.list_stops(control, store, None)

    assert (stop["session_id"], stop["gate_id"]) == (session_id, gate.id)
    assert stop["awaiting"] == "orchestrator"
    assert stop["human_resolutions"] == []
    assert stop["accept_must_name"] == []


def test_cli_submit_refusal_writes_nothing_and_enqueues_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fake_queue: InMemoryQueueAdapter
) -> None:
    store_path = tmp_path / "s.sqlite"
    session_id, gate_id = _sqlite_stop(store_path, CheckStatus.UNVERIFIABLE)
    before = _stored(store_path, session_id)

    code, payload = _cli(
        capsys,
        "submit",
        "--store-path", str(store_path),
        "--session-id", session_id,
        "--gate-id", gate_id,
        "--resolution", "accept",
        "--accept-check", "first_attempt_check",
        "--actor", "operator",
        *_QUEUE_ARGS,
    )

    after = _stored(store_path, session_id)
    assert code != 0
    assert payload["ok"] is False and payload["reason"] == "DecisionRefusedError"
    assert after.version == before.version
    assert after.decisions == []
    assert _pending(fake_queue) == 0


def test_cli_submit_applies_enqueues_and_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fake_queue: InMemoryQueueAdapter
) -> None:
    store_path = tmp_path / "s.sqlite"
    session_id, gate_id = _sqlite_stop(store_path, CheckStatus.UNVERIFIABLE)
    argv = (
        "submit",
        "--store-path", str(store_path),
        "--session-id", session_id,
        "--gate-id", gate_id,
        "--resolution", "redo",
        "--actor", "operator",
        "--reason", "try again",
        "--decision-id", "dec-cli-1",
        *_QUEUE_ARGS,
    )

    code, payload = _cli(capsys, *argv)
    applied = _stored(store_path, session_id)
    assert code == 0
    assert payload["decision_id"] == "dec-cli-1"
    assert (payload["duplicate"], payload["enqueued"]) == (False, True)
    assert (payload["session_status"], payload["node_status"]) == ("running", "queued")
    assert _pending(fake_queue) == 1

    code, payload = _cli(capsys, *argv)
    again = _stored(store_path, session_id)
    assert code == 0
    assert (payload["duplicate"], payload["enqueued"]) == (True, True)
    assert again.version == applied.version
    assert [fact.id for fact in again.decisions] == ["dec-cli-1"]
    assert _pending(fake_queue) == 2

    # Negative 8: the same decision id with other content is refused.
    conflicting = tuple("fail_session" if item == "redo" else item for item in argv)
    code, payload = _cli(capsys, *conflicting)
    assert code != 0 and payload["reason"] == "DecisionRefusedError"
    assert _stored(store_path, session_id).version == applied.version
    assert _pending(fake_queue) == 2


def test_cli_submit_without_queue_reports_how_to_continue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store_path = tmp_path / "s.sqlite"
    session_id, gate_id = _sqlite_stop(store_path, CheckStatus.UNVERIFIABLE)

    code, payload = _cli(
        capsys,
        "submit",
        "--store-path", str(store_path),
        "--session-id", session_id,
        "--gate-id", gate_id,
        "--resolution", "redo",
        "--actor", "operator",
    )

    assert code == 0
    assert payload["enqueued"] is False
    assert session_id in str(payload["hint"])
