"""Actual session-main trajectories used by retired hub regression migrations."""

from __future__ import annotations

import json
from types import SimpleNamespace

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    InMemorySessionStore,
    SessionService,
)
from hydramind.gating import GateRegistry
from hydramind.orchestration import GoalDrivenOrchestratorAgent, GoalSpec
from hydramind.orchestration.planning_contracts import validate_goal_workflow_proposal
from hydramind.testing import MockProvider, ScriptedTurn


def task(key: str, actor: str, *, requires: tuple[str, ...] = ()) -> dict:
    return {"key": key, "role": actor, "description": f"Explicit task for {actor}",
            "execution_mode": "subagent", "requires": list(requires)}


def plan(actor: str) -> str:
    return json.dumps({"name": "one-main-regression", "tasks": [task("first", actor)]})


def add(actor: str, *, requires: tuple[str, ...] = ()) -> str:
    return json.dumps({"add_tasks": [task("second", actor, requires=requires)]})


def conclude_main(*keys: str) -> str:
    return json.dumps({"complete": True, "result_nodes": list(keys)})


def main_agent(turns, *, store=None, max_rounds=5, emitter=None):
    store = store if store is not None else InMemorySessionStore()
    service = SessionService(store, goal_workflow_admission=validate_goal_workflow_proposal, emitter=emitter)
    control = ControlPlane(service, gate_fn=GateRegistry(
        profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
    ).to_gate_fn())
    provider = MockProvider(scripted=[t if isinstance(t, ScriptedTurn) else ScriptedTurn(content=t)
                                     for t in turns])
    agent = GoalDrivenOrchestratorAgent(provider=provider, control=control,
        max_decision_rounds=max_rounds, decision_rounds_threshold=0, emitter=emitter)
    return SimpleNamespace(agent=agent, provider=provider, service=service, control=control, store=store)


async def run_main_trajectory(actor: str, *, following: str | None = None, relay: bool = False):
    first_output = f"committed result of {actor}"
    turns = [plan(actor), first_output]
    if following is not None:
        turns.extend([add(following, requires=("first",) if relay else ()), f"committed result of {following}"])
    turns.append(conclude_main("second" if following else "first"))
    run = main_agent(turns)
    session = await run.agent.start_goal(GoalSpec(objective="Main owns the regression assignment stream"))
    run.result = await run.agent.run_session(session.id)
    run.session = await run.service.get_session(session.id)
    run.first_output = first_output
    return run


def model_roles(run) -> tuple[str, ...]:
    return tuple(call["role"] for call in run.provider.invocations)


def visible(call) -> str:
    return json.dumps([message.model_dump(mode="json") for message in call["messages"]])


async def rebuild_at_boundary(actor: str, *, after_worker: bool):
    first = main_agent([plan(actor), f"committed result of {actor}"] if after_worker else [plan(actor)])
    session = await first.agent.start_goal(GoalSpec(objective="Resume the committed main assignment"))
    if after_worker:
        driver = await first.agent._agent_for_session(session.id)
        await driver.run_session(session.id)
    before = await first.service.get_session(session.id)
    rebuilt = main_agent([conclude_main("first")] if after_worker
                         else [f"committed result of {actor}", conclude_main("first")], store=first.store)
    rebuilt.result = await rebuilt.agent.run_session(session.id)
    rebuilt.session = await rebuilt.service.get_session(session.id)
    return first, before, rebuilt
