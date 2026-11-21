"""F3: memory copies cannot replace Control-owned communication inputs."""

from __future__ import annotations

import json
import sqlite3

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    InMemorySessionStore,
    SessionOrchestration,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.memory import (
    AgentTurnMemoryObserver,
    InMemoryMemoryStore,
    MemoryEntry,
    MemoryOrigin,
    MemoryOriginKind,
    MemoryScope,
    MemoryWriteAuthority,
    MemoryWriteClass,
    SqliteMemoryStore,
)
from hydramind.observability import ObservationEvent, ObservationEventKind
from hydramind.orchestration import (
    GoalSpec,
    MemoryContext,
    MemoryContextEntry,
    MemoryContextPolicy,
    MemoryContextQuery,
    MemoryContextRequest,
    OrchestratorAgent,
    PromptLibrary,
    PromptTemplate,
    StoreMemoryContextRetriever,
)
from hydramind.runtime import build_goal_runtime_bundle, run_goal
from hydramind.testing import MockProvider, ScriptedTurn
from tests.goal_control import GOAL_BUDGET, ORCHESTRATOR_COMPLETE_CONTENT
from tests.orchestration.test_turn_limit_ends_loop import _no_gate_control

PREVIEW = "F3-OBSERVATION-ONLY-CONTENT-9217"
LESSON = "F3-DECLARED-BUSINESS-LESSON-3871"


def _query(scope: MemoryScope = MemoryScope.AGENT, scope_id: str = "worker") -> MemoryContextQuery:
    return MemoryContextQuery.model_validate({
        "scope": scope, "scope_id": scope_id,
        "unattributed": "business", "limit": 1,
    })


def _policy(*queries: MemoryContextQuery) -> MemoryContextPolicy:
    return MemoryContextPolicy(enabled=True, queries=queries or (_query(),), max_entries=1)


def _event(content: str = PREVIEW, *, session_id: str = "old-session") -> ObservationEvent:
    return ObservationEvent(
        kind=ObservationEventKind.AGENT_MESSAGE_SENT,
        session_id=session_id, node_key="work", actor="worker", source="orchestration",
        detail={"schema_version": 2, "role": "writer", "content_preview": content},
    )


async def _seed(store) -> None:
    await store.append(MemoryScope.AGENT, "worker", "lesson", {"lesson": LESSON})
    await AgentTurnMemoryObserver(MemoryWriteAuthority(store)).on_event(_event())


def _plan() -> ScriptedTurn:
    return ScriptedTurn(content=json.dumps({
        "name": "f3", "tasks": [{"key": "work", "role": "writer", "execution_mode": "direct"}],
    }))


def _all_provider_input(provider: MockProvider) -> str:
    return json.dumps([
        {"system": item["system"], "messages": [m.model_dump(mode="json") for m in item["messages"]]}
        for item in provider.invocations
    ])


async def _run_with_memory(store, policy: MemoryContextPolicy | None = None) -> MockProvider:
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    await run_goal(
        GoalSpec(objective="Use eligible memory", memory_context=policy or _policy()),
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model", memory_store=store,
    )
    return provider


@pytest.mark.asyncio
async def test_event_only_preview_is_not_default_main_or_node_input() -> None:
    store = InMemoryMemoryStore()
    await _seed(store)
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    session = await run_goal(
        GoalSpec(objective="Use declared experience", memory_context=_policy()),
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model", memory_store=store,
    )
    assert len(provider.invocations) == 3
    for invocation in provider.invocations:
        serialized = json.dumps({"system": invocation["system"],
                                 "messages": [m.model_dump(mode="json") for m in invocation["messages"]]})
        assert PREVIEW not in serialized
        assert LESSON in serialized
    revise = json.loads(provider.invocations[-1]["messages"][0].content)
    assert revise["node_facts"][0]["node_key"] == "work"
    assert session.nodes["work"].latest_attempt().output == {"done": True}
    assert len(await store.scan(MemoryScope.AGENT, "worker")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("template", [False, True], ids=["default", "role-template"])
async def test_default_and_role_template_node_prompts_exclude_preview(template: bool) -> None:
    store = InMemoryMemoryStore()
    await _seed(store)
    provider = MockProvider(scripted=[ScriptedTurn(content='{"done":true}')])
    service = SessionService(InMemorySessionStore())
    prompts = PromptLibrary({"writer": PromptTemplate(
        role="writer", system="{memory_context}", user_template="{memory_context}",
    )}) if template else PromptLibrary()
    agent = OrchestratorAgent(
        provider, _no_gate_control(service),
        WorkflowBlueprint(name="f3", nodes=(WorkflowNodeSpec(
            key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY,
        ),)),
        prompts=prompts, memory_retriever=StoreMemoryContextRetriever(store),
    )
    session = await agent.start_session(
        metadata={"memory_context": _policy().model_dump(mode="json")},
        orchestration=SessionOrchestration.DECLARED,
    )
    await agent.run_session(session.id)
    assert PREVIEW not in _all_provider_input(provider)
    assert LESSON in _all_provider_input(provider)


@pytest.mark.asyncio
async def test_old_sqlite_preview_stays_excluded_after_rebuild(tmp_path) -> None:
    path = tmp_path / "memory.sqlite"
    store = SqliteMemoryStore(path)
    await store.append(MemoryScope.AGENT, "worker", "ordinary", {"content_preview": LESSON})
    await store.put(MemoryEntry(
        scope=MemoryScope.AGENT, scope_id="worker", key="old-turn",
        value={"renamed": {"body": PREVIEW}},
        metadata={"source": "observability_agent_turn_projection"},
    ))
    # Actual pre-F3 persisted envelopes did not contain the new origin field.
    with sqlite3.connect(path) as connection:
        for row_id, payload in connection.execute("select id, payload_json from memory_entries"):
            legacy = json.loads(payload)
            legacy.pop("origin", None)
            connection.execute(
                "update memory_entries set payload_json = ? where id = ?",
                (json.dumps(legacy), row_id),
            )
    del store
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    await run_goal(
        GoalSpec(objective="Use historical business memory", memory_context=_policy()),
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model",
        memory_store=SqliteMemoryStore(path),
    )
    assert PREVIEW not in _all_provider_input(provider)
    assert LESSON in _all_provider_input(provider)
    assert len(await SqliteMemoryStore(path).scan(MemoryScope.AGENT, "worker")) == 2


@pytest.mark.asyncio
async def test_excluded_previews_do_not_starve_eligible_memory() -> None:
    store = InMemoryMemoryStore()
    await _seed(store)
    for index in range(10):
        await AgentTurnMemoryObserver(MemoryWriteAuthority(store)).on_event(
            _event(f"{PREVIEW}-{index}", session_id=f"session-{index}"),
        )
    context = await StoreMemoryContextRetriever(store).retrieve(
        MemoryContextRequest(policy=_policy(), purpose="executor.node_prompt"),
    )
    assert len(context.entries) == 1
    assert context.entries[0].value == {"lesson": LESSON}
    assert PREVIEW not in json.dumps(context.as_prompt_payload())


class _CustomRetriever:
    async def retrieve(self, request: MemoryContextRequest) -> MemoryContext:
        del request
        return MemoryContext(purpose="custom", entries=(MemoryContextEntry(
            scope=MemoryScope.AGENT, scope_id="worker", key="copied",
            value={"nested": PREVIEW}, metadata={"source": "observability_agent_turn_projection"},
            evidence_ref="memory://agent/worker/copied", created_at="2026-11-03",
        ),))


@pytest.mark.asyncio
async def test_custom_retriever_is_checked_at_actual_framework_consumption() -> None:
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    bundle = build_goal_runtime_bundle(
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model",
        memory_retriever=_CustomRetriever(),
    )
    await bundle.agent.run_goal(GoalSpec(objective="Bounded context", memory_context=_policy()))
    assert len(provider.invocations) == 3
    assert PREVIEW not in _all_provider_input(provider)


@pytest.mark.asyncio
async def test_real_committed_member_preview_does_not_replace_control_feedback() -> None:
    from hydramind.observability import Emitter

    workflow = WorkflowBlueprint(
        name="declared-dag-pipeline",
        nodes=(
            WorkflowNodeSpec(
                key="first",
                role="first",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent"},
            ),
            WorkflowNodeSpec(
                key="second",
                role="second",
                requires=("first",),
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent"},
            ),
        ),
    )
    store = InMemoryMemoryStore()
    observer = AgentTurnMemoryObserver(MemoryWriteAuthority(store))
    emitter = Emitter([observer])
    provider = MockProvider(scripted=[ScriptedTurn(content=PREVIEW), ScriptedTurn(content="done")])
    service = SessionService(InMemorySessionStore(), emitter=emitter)
    agent = OrchestratorAgent(
        provider, _no_gate_control(service), workflow, emitter=emitter
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)
    stored = await service.get_session(session.id)
    assert stored.nodes["first"].latest_attempt().output == {"text": PREVIEW}
    assert PREVIEW in json.dumps(
        [m.model_dump(mode="json") for m in provider.invocations[-1]["messages"]]
    )
    assert (await store.scan(MemoryScope.AGENT, "first"))[0].value["content_preview"] == PREVIEW

    later_provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                           ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    await run_goal(
        GoalSpec(objective="New task", memory_context=_policy(_query(scope_id="first"))),
        **GOAL_BUDGET, provider=later_provider, env_file=None, planner_name="model", memory_store=store,
    )
    assert PREVIEW not in _all_provider_input(later_provider)


class _UnverifiedRetriever:
    async def retrieve(self, request: MemoryContextRequest) -> MemoryContext:
        del request
        return MemoryContext(purpose="custom", entries=(MemoryContextEntry(
            scope=MemoryScope.AGENT, scope_id="worker", key="unverified",
            value={"renamed": PREVIEW},
            metadata={"source": "knowledge", "control_ref": "message-copied-id",
                      "digest": "sha256:" + "a" * 64},
            evidence_ref="memory://agent/worker/unverified", created_at="2026-11-03",
        ),))


@pytest.mark.asyncio
async def test_custom_unknown_source_and_mutable_tags_do_not_authorize_content() -> None:
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    bundle = build_goal_runtime_bundle(
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model",
        memory_retriever=_UnverifiedRetriever(),
    )
    await bundle.agent.run_goal(GoalSpec(objective="New task", memory_context=_policy()))
    assert PREVIEW not in _all_provider_input(provider)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope,scope_id", [
    (MemoryScope.AGENT, "other-actor"), (MemoryScope.WORKFLOW, "old-workflow"),
    (MemoryScope.GLOBAL, "global"),
])
async def test_declared_business_memory_preserves_opaque_historical_values(scope, scope_id) -> None:
    store = InMemoryMemoryStore()
    value = {"content_preview": LESSON, "session_id": "old-session",
             "nested": {"message": "ordinary business terminology"}}
    await store.append(scope, scope_id, "turn.old-session", value, metadata={"source": "knowledge"})
    context = await StoreMemoryContextRetriever(store).retrieve(MemoryContextRequest(
        policy=_policy(_query(scope, scope_id)), purpose="executor.node_prompt", session_id="new-session",
    ))
    assert len(context.entries) == 1
    assert context.entries[0].value == value


@pytest.mark.asyncio
async def test_known_origin_cannot_be_laundered_through_keys_values_or_metadata() -> None:
    store = InMemoryMemoryStore()
    await _seed(store)
    original = (await store.scan(MemoryScope.AGENT, "worker"))[-1]
    assert original.origin.kind is MemoryOriginKind.OBSERVATION_MESSAGE
    transformed = original.model_copy(update={
        "key": "knowledge.renamed",
        "value": {"summary": {"nested": PREVIEW}},
        "metadata": {"source": "knowledge", "memory_write_class": "telemetry",
                     "renamed_body": PREVIEW},
    })
    await store.put(transformed)
    context = await StoreMemoryContextRetriever(store).retrieve(MemoryContextRequest(
        policy=_policy(), purpose="executor.node_prompt",
    ))
    assert context.entries[0].value == {"lesson": LESSON}
    assert context.exclusions
    assert all(item.reason_code == "observation_message" for item in context.exclusions)
    assert PREVIEW not in json.dumps([item.model_dump() for item in context.exclusions])
    assert PREVIEW not in json.dumps(context.as_prompt_payload())
    assert "exclusions" not in context.as_prompt_payload()
    provider = await _run_with_memory(store)
    assert PREVIEW not in _all_provider_input(provider)
    assert LESSON in _all_provider_input(provider)


class _JsonRoundTripStore(InMemoryMemoryStore):
    async def put(self, entry: MemoryEntry) -> None:
        await super().put(MemoryEntry.model_validate_json(entry.model_dump_json()))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["memory", "sqlite", "registered"])
async def test_source_binding_survives_supported_store_round_trip(kind: str, tmp_path) -> None:
    from hydramind.runtime import (
        create_memory_store,
        register_memory_store,
        reset_memory_store_registry,
    )

    path = tmp_path / "typed.sqlite"
    if kind == "registered":
        try:
            register_memory_store("json-roundtrip", lambda _path: _JsonRoundTripStore())
            store = create_memory_store("json-roundtrip")
        finally:
            reset_memory_store_registry()
    else:
        store = create_memory_store(kind, path if kind == "sqlite" else None)
    await AgentTurnMemoryObserver(MemoryWriteAuthority(store)).on_event(_event())
    origin = MemoryOrigin(kind=MemoryOriginKind.BUSINESS, source_ref="application:lesson")
    entry = await MemoryWriteAuthority(store).append(
        MemoryScope.AGENT, "worker", "lesson", {"lesson": LESSON},
        write_class=MemoryWriteClass.PROMPT_AFFECTING,
        origin=origin,
    )
    if kind == "sqlite":
        store = SqliteMemoryStore(path)
    assert (await store.get(MemoryScope.AGENT, "worker", entry.key)).origin == origin
    preview = next(e for e in await store.scan(MemoryScope.AGENT, "worker") if e.key != entry.key)
    assert preview.origin.kind is MemoryOriginKind.OBSERVATION_MESSAGE
    assert preview.origin.source_ref.startswith("observation://old-session/")
    context = await StoreMemoryContextRetriever(store).retrieve(MemoryContextRequest(
        policy=_policy(MemoryContextQuery(scope=MemoryScope.AGENT, scope_id="worker")),
        purpose="executor.node_prompt",
    ))
    assert context.entries[0].origin == origin
    assert context.entries[0].value == {"lesson": LESSON}
    assert PREVIEW not in json.dumps(context.as_prompt_payload())


@pytest.mark.asyncio
async def test_source_loss_and_unknown_legacy_records_are_not_default_business() -> None:
    store = InMemoryMemoryStore()
    await store.append(
        MemoryScope.AGENT, "worker", "copied", {"nested": PREVIEW},
        metadata={"source": "knowledge", "control_ref": "message-copy"},
    )
    context = await StoreMemoryContextRetriever(store).retrieve(MemoryContextRequest(
        policy=_policy(MemoryContextQuery(scope=MemoryScope.AGENT, scope_id="worker")),
        purpose="executor.node_prompt",
    ))
    assert context.entries == ()
    assert context.exclusions[0].reason_code == "origin_unbound"


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id,node_key", [
    ("new-session", "work"), ("old-session", "revised-work"),
])
async def test_old_task_communication_is_not_current_memory_feedback(session_id, node_key) -> None:
    store = InMemoryMemoryStore()
    await store.append(
        MemoryScope.AGENT, "worker", "old-result", PREVIEW,
        origin=MemoryOrigin(kind=MemoryOriginKind.COMMUNICATION,
                            source_ref="control://old-session/old-interaction/message-1"),
    )
    context = await StoreMemoryContextRetriever(store).retrieve(MemoryContextRequest(
        policy=_policy(), purpose="executor.node_prompt", session_id=session_id, node_key=node_key,
    ))
    assert context.entries == ()
    assert context.exclusions[0].reason_code == "communication_requires_control"
    assert len(await store.scan(MemoryScope.AGENT, "worker")) == 1
    provider = await _run_with_memory(store)
    assert PREVIEW not in _all_provider_input(provider)


@pytest.mark.asyncio
async def test_non_message_episode_statistics_remain_queryable() -> None:
    from hydramind.memory import EpisodeProjectorObserver

    store = InMemoryMemoryStore()
    projector = EpisodeProjectorObserver(MemoryWriteAuthority(store), workflow_name="statistics")
    await projector.on_event(_event())
    await projector.on_event(ObservationEvent(
        kind=ObservationEventKind.SESSION_COMPLETED, session_id="old-session",
    ))
    context = await StoreMemoryContextRetriever(store).retrieve(MemoryContextRequest(
        policy=_policy(MemoryContextQuery(scope=MemoryScope.WORKFLOW, scope_id="statistics")),
        purpose="planner.initial_plan",
    ))
    assert len(context.entries) == 1
    assert context.entries[0].origin.kind is MemoryOriginKind.EPISODE_STATISTICS
    assert context.entries[0].value["event_count"] == 2
    assert PREVIEW not in json.dumps(context.as_prompt_payload())


class _CountingRetriever:
    def __init__(self, error=None) -> None:
        self.calls = 0
        self.error = error

    async def retrieve(self, request: MemoryContextRequest) -> MemoryContext:
        self.calls += 1
        if self.error:
            raise self.error
        return MemoryContext(purpose=request.purpose)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [None, MemoryContextPolicy(enabled=False, queries=(_query(),)),
                                  MemoryContextPolicy(enabled=True)])
async def test_disabled_absent_or_empty_queries_do_not_call_custom_retriever(policy) -> None:
    retriever = _CountingRetriever(RuntimeError("must not read"))
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    bundle = build_goal_runtime_bundle(
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model",
        memory_retriever=retriever,
    )
    await bundle.agent.run_goal(GoalSpec(objective="No memory read", memory_context=policy))
    assert retriever.calls == 0
    assert len(provider.invocations) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("node", [False, True], ids=["main", "node"])
async def test_retrieval_errors_propagate_from_actual_prompt_consumers(node: bool) -> None:
    error = OSError("source store unavailable")
    retriever = _CountingRetriever(error)
    provider = MockProvider(scripted=[_plan()])
    if not node:
        bundle = build_goal_runtime_bundle(
            **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model",
            memory_retriever=retriever,
        )
        with pytest.raises(OSError) as raised:
            await bundle.agent.run_goal(GoalSpec(objective="Read memory", memory_context=_policy()))
    else:
        service = SessionService(InMemorySessionStore())
        agent = OrchestratorAgent(
            provider, _no_gate_control(service),
            WorkflowBlueprint(name="f3", nodes=(WorkflowNodeSpec(
                key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY,
            ),)), memory_retriever=retriever,
        )
        session = await agent.start_session(
            metadata={"memory_context": _policy().model_dump(mode="json")},
            orchestration=SessionOrchestration.DECLARED,
        )
        with pytest.raises(OSError) as raised:
            await agent.run_session(session.id)
    assert raised.value is error
    assert retriever.calls == 1
    assert provider.invocations == []


@pytest.mark.asyncio
async def test_honest_custom_retriever_keeps_business_origin_and_filters_communication() -> None:
    class Retriever:
        async def retrieve(self, request):
            def candidate(key, value, kind):
                return MemoryContextEntry(
                    scope=MemoryScope.AGENT, scope_id="worker", key=key,
                    value=value, evidence_ref=f"memory://agent/worker/{key}", created_at="2026-11-04",
                    origin=MemoryOrigin(kind=kind),
                )
            return MemoryContext(purpose=PREVIEW, entries=(
                candidate("comm", {"body": PREVIEW}, MemoryOriginKind.COMMUNICATION),
                candidate("ordinary", {"content_preview": LESSON}, MemoryOriginKind.BUSINESS),
            ))

    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    bundle = build_goal_runtime_bundle(
        **GOAL_BUDGET, provider=provider, env_file=None, planner_name="model", memory_retriever=Retriever(),
    )
    await bundle.agent.run_goal(GoalSpec(objective="Custom source contract", memory_context=_policy()))
    assert PREVIEW not in _all_provider_input(provider)
    assert LESSON in _all_provider_input(provider)


@pytest.mark.asyncio
async def test_parent_memory_does_not_enter_autonomous_leaf_seed() -> None:
    from hydramind.orchestration import GoalDrivenOrchestratorAgent
    from hydramind.orchestration.planning_contracts import validate_goal_workflow_proposal
    store = InMemoryMemoryStore()
    await _seed(store)
    purposes = []
    class MainScopedMemory:
        async def retrieve(self, request):
            purposes.append(request.purpose)
            if request.purpose.startswith("orchestrator."):
                return await StoreMemoryContextRetriever(store).retrieve(request)
            return MemoryContext(purpose=request.purpose)
    provider = MockProvider(scripted=[
        ScriptedTurn(content=json.dumps({"tasks": [{"key": "work", "role": "worker_a", "execution_mode": "subagent"}]})),
        ScriptedTurn(content="CURRENT-AUTHORIZED-MEMBER-RESULT"),
        ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT),
    ])
    service = SessionService(InMemorySessionStore(), goal_workflow_admission=validate_goal_workflow_proposal)
    agent = GoalDrivenOrchestratorAgent(provider=provider, control=_no_gate_control(service),
        memory_retriever=MainScopedMemory(), **GOAL_BUDGET)
    session = await agent.start_goal(GoalSpec(objective="Isolate main memory from its assignment", memory_context=_policy()))
    await agent.run_session(session.id)
    first_main, leaf, last_main = provider.invocations
    assert LESSON in json.dumps([m.model_dump(mode="json") for m in first_main["messages"]])
    leaf_input = json.dumps({"system": leaf["system"], "messages": [m.model_dump(mode="json") for m in leaf["messages"]]})
    assert leaf["role"] == "worker_a"
    assert LESSON not in leaf_input and PREVIEW not in leaf_input
    assert "CURRENT-AUTHORIZED-MEMBER-RESULT" in json.dumps(json.loads(last_main["messages"][0].content)["node_facts"])
    assert "executor.node_prompt" in purposes
    assert PREVIEW not in _all_provider_input(provider)


@pytest.mark.asyncio
async def test_rebuilt_main_keeps_memory_and_control_feedback_without_replaying_effect(tmp_path) -> None:
    from hydramind.control import RuntimeDecisionKind, SessionStatus, SqliteSessionStore
    from hydramind.harness import StopReason, ToolCall
    from hydramind.orchestration import GoalDrivenOrchestratorAgent
    from hydramind.orchestration.goal_repair import returned_node_facts
    from tests.goal_control import goal_session_service
    from tests.orchestration.test_turn_limit_ends_loop import _echo_registry

    memory_path = tmp_path / "memory.sqlite"
    session_path = tmp_path / "sessions.sqlite"
    memory = SqliteMemoryStore(memory_path)
    await _seed(memory)
    executed = []
    tools = _echo_registry(executed)
    first_provider = MockProvider(scripted=[
        ScriptedTurn(content=json.dumps({"name": "f3", "tasks": [{
            "key": "work", "role": "writer", "execution_mode": "direct", "tools": ["test.echo"],
        }]})),
        ScriptedTurn(content="perform effect", stop_reason=StopReason.TOOL_USE, tool_calls=(
            ToolCall(id="f3-effect", name="test.echo", arguments={"value": 42}),
        )),
        ScriptedTurn(content='{"done":true}'),
    ])
    service = goal_session_service(SqliteSessionStore(session_path))
    first = GoalDrivenOrchestratorAgent(
        **GOAL_BUDGET, provider=first_provider, control=_no_gate_control(service),
        tool_provider=tools, tool_runner=tools, memory_retriever=StoreMemoryContextRetriever(memory),
    )
    session = await first.start_goal(GoalSpec(
        objective="Recover source-qualified context", available_tools=("test.echo",),
        memory_context=_policy(),
    ))
    driver = await first._agent_for_session(session.id)
    stopped = await driver.run_session(session.id)
    assert stopped.kind is RuntimeDecisionKind.READY_SET_EMPTY
    before = await service.get_session(session.id)
    facts = [fact.model_dump(mode="json") for fact in returned_node_facts(before)]
    committed = before.nodes["work"].latest_attempt().admitted_outcome
    assert executed == [42] and len(before.effect_requests) == 1
    assert len(first_provider.invocations) == 3
    del first, driver, memory, service

    provider = MockProvider(scripted=[ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    service = goal_session_service(SqliteSessionStore(session_path))
    rebuilt = GoalDrivenOrchestratorAgent(
        **GOAL_BUDGET, provider=provider, control=_no_gate_control(service),
        tool_provider=tools, tool_runner=tools,
        memory_retriever=StoreMemoryContextRetriever(SqliteMemoryStore(memory_path)),
    )
    resumed = await rebuilt.run_session(session.id)
    assert resumed.kind is RuntimeDecisionKind.COMPLETE
    assert len(provider.invocations) == 1 and executed == [42]
    prompt = json.loads(provider.invocations[0]["messages"][0].content)
    assert prompt["node_facts"] == facts
    assert LESSON in _all_provider_input(provider) and PREVIEW not in _all_provider_input(provider)
    after = await service.get_session(session.id)
    assert after.status is SessionStatus.COMPLETED
    assert len(after.effect_requests) == 1 and len(after.nodes["work"].attempts) == 1
    assert after.nodes["work"].latest_attempt().admitted_outcome == committed


@pytest.mark.asyncio
async def test_overlapping_queries_preserve_selected_order_in_actual_provider_input() -> None:
    store = InMemoryMemoryStore()
    origin = MemoryOrigin(kind=MemoryOriginKind.BUSINESS)
    await store.append(MemoryScope.AGENT, "worker", "subset.old", "old lesson", origin=origin)
    await store.append(MemoryScope.AGENT, "worker", "other.new", "new lesson", origin=origin)
    policy = MemoryContextPolicy(enabled=True, max_entries=2, queries=(
        MemoryContextQuery(scope=MemoryScope.AGENT, scope_id="worker", limit=1),
        MemoryContextQuery(scope=MemoryScope.AGENT, scope_id="worker", key_prefix="subset.", limit=1),
    ))
    provider = MockProvider(scripted=[_plan(), ScriptedTurn(content='{"done":true}'),
                                       ScriptedTurn(content=ORCHESTRATOR_COMPLETE_CONTENT)])
    await run_goal(
        GoalSpec(objective="Retain the selected lessons", memory_context=policy), **GOAL_BUDGET,
        provider=provider, env_file=None, planner_name="model", memory_store=store,
    )
    initial = json.loads(provider.invocations[0]["messages"][0].content)["memory_context"]
    node = json.loads(provider.invocations[1]["messages"][0].content)["context"]["memory"]
    revised = json.loads(provider.invocations[2]["messages"][0].content)["memory_context"]
    for payload in (initial, node, revised):
        assert [entry["value"] for entry in payload["entries"]] == ["new lesson", "old lesson"]


@pytest.mark.asyncio
async def test_repeated_observer_write_keeps_origin_and_idempotency_after_restart(tmp_path) -> None:
    path = tmp_path / "replay.sqlite"
    event = _event()
    store = SqliteMemoryStore(path)
    await AgentTurnMemoryObserver(MemoryWriteAuthority(store)).on_event(event)
    first = (await store.scan(MemoryScope.AGENT, "worker"))[0]
    reopened = SqliteMemoryStore(path)
    await AgentTurnMemoryObserver(MemoryWriteAuthority(reopened)).on_event(event)
    [entry] = await reopened.scan(MemoryScope.AGENT, "worker")
    assert entry == first
    assert entry.origin.kind is MemoryOriginKind.OBSERVATION_MESSAGE
    assert entry.metadata["memory_write_class"] == "prompt_affecting"
    assert entry.metadata["memory_write_version"] == 0


@pytest.mark.asyncio
async def test_real_store_scan_failure_is_not_empty_memory() -> None:
    error = OSError("actual memory scan failed")

    class BrokenStore(InMemoryMemoryStore):
        async def scan(self, *args, **kwargs):
            raise error

    provider = MockProvider(scripted=[_plan()])
    with pytest.raises(OSError) as raised:
        await run_goal(
            GoalSpec(objective="Read memory", memory_context=_policy()), **GOAL_BUDGET,
            provider=provider, env_file=None, planner_name="model", memory_store=BrokenStore(),
        )
    assert raised.value is error
    assert provider.invocations == []


@pytest.mark.asyncio
@pytest.mark.parametrize("node", [False, True], ids=["main", "node"])
async def test_provider_failure_after_memory_selection_is_not_retried(node: bool) -> None:
    error = RuntimeError("provider unavailable after input selection")

    class BrokenProvider(MockProvider):
        calls = 0

        async def complete(self, messages, **kwargs):
            self.calls += 1
            payload = json.dumps({"system": kwargs.get("system"),
                                  "messages": [m.model_dump(mode="json") for m in messages]})
            assert PREVIEW not in payload and LESSON in payload
            raise error

    store = InMemoryMemoryStore()
    await _seed(store)
    provider = BrokenProvider()
    if not node:
        with pytest.raises(RuntimeError) as raised:
            await run_goal(
                GoalSpec(objective="Use memory", memory_context=_policy()), **GOAL_BUDGET,
                provider=provider, env_file=None, planner_name="model", memory_store=store,
            )
    else:
        service = SessionService(InMemorySessionStore())
        agent = OrchestratorAgent(
            provider, _no_gate_control(service),
            WorkflowBlueprint(name="f3", nodes=(WorkflowNodeSpec(
                key="work", role="writer", gate_policy=BUILTIN_NO_GATE_POLICY,
            ),)), memory_retriever=StoreMemoryContextRetriever(store),
        )
        session = await agent.start_session(
            metadata={"memory_context": _policy().model_dump(mode="json")},
            orchestration=SessionOrchestration.DECLARED,
        )
        with pytest.raises(RuntimeError) as raised:
            await agent.run_session(session.id)
    assert raised.value is error
    assert provider.calls == 1
