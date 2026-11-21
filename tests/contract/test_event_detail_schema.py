"""Contract tests for versioned/typed load-bearing event-detail payloads (S3a + M3-RETIRE v2).

These guard the cross-layer evidence contract between observation events and the
memory projectors: the consumed detail of ``AGENT_MESSAGE_SENT`` and
``AGENT_TURN_*`` must carry ``schema_version == 2`` (with retired TEAM/interaction
keys removed), ``TOOL_CALL_STARTED`` remains at ``schema_version == 1``, and
unsupported versions are rejected explicitly rather than silently mis-read.
"""

from __future__ import annotations

import pytest

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    ControlPlane,
    InMemorySessionStore,
    SessionOrchestration,
    SessionService,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.gating import GateRegistry
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.observability.event_details import (
    AGENT_EVENT_DETAIL_SCHEMA_VERSION,
    EVENT_DETAIL_SCHEMA_VERSION,
    AgentMessageSentDetail,
    AgentTurnDetail,
    ToolCallStartedDetail,
)
from hydramind.orchestration import OrchestratorAgent
from hydramind.testing import MockProvider, ScriptedTurn

_RETIRED_AGENT_KEYS = ("interaction_id", "turn_index", "team_id", "topology", "workspace_id")


def _agent_turn_detail() -> dict[str, object]:
    return {
        "schema_version": AGENT_EVENT_DETAIL_SCHEMA_VERSION,
        "role": "writer",
        "model_hint": "balanced",
    }


def test_agent_event_detail_v2_drops_retired_interaction_fields() -> None:
    assert AGENT_EVENT_DETAIL_SCHEMA_VERSION == 2
    for key in _RETIRED_AGENT_KEYS:
        assert key not in AgentTurnDetail.model_fields
        assert key not in AgentMessageSentDetail.model_fields


def test_agent_message_sent_detail_round_trips() -> None:
    raw = {**_agent_turn_detail(), "content_preview": "draft v1"}
    typed = AgentMessageSentDetail.from_event_detail(raw)

    assert typed.schema_version == AGENT_EVENT_DETAIL_SCHEMA_VERSION
    assert typed.role == "writer"
    assert typed.content_preview == "draft v1"
    dumped = typed.model_dump()
    for key, value in raw.items():
        assert dumped[key] == value


def test_agent_turn_detail_round_trips() -> None:
    typed = AgentTurnDetail.from_event_detail(_agent_turn_detail())
    assert typed.schema_version == AGENT_EVENT_DETAIL_SCHEMA_VERSION
    assert typed.role == "writer"


def test_tool_call_started_detail_round_trips() -> None:
    raw = {
        "schema_version": EVENT_DETAIL_SCHEMA_VERSION,
        "round": 1,
        "tool_call_id": "call-1",
        "tool_name": "search",
        "arguments": {"q": "x"},
    }
    typed = ToolCallStartedDetail.from_event_detail(raw)
    assert typed.schema_version == EVENT_DETAIL_SCHEMA_VERSION
    assert typed.tool_name == "search"
    assert typed.round == 1
    assert typed.tool_call_id == "call-1"
    # extra="allow" keeps unmodeled keys (e.g. arguments) available.
    assert typed.model_dump()["arguments"] == {"q": "x"}


def test_tool_call_started_missing_schema_version_is_accepted_as_v1() -> None:
    typed = ToolCallStartedDetail.from_event_detail({"tool_name": "search", "round": 1})
    assert typed.schema_version == EVENT_DETAIL_SCHEMA_VERSION
    assert typed.tool_name == "search"


@pytest.mark.parametrize("model", [AgentMessageSentDetail, AgentTurnDetail])
@pytest.mark.parametrize("payload", [{}, {"schema_version": 1}, {"schema_version": 3}])
def test_agent_detail_v2_rejects_missing_v1_or_future_schema_version(
    model: type[AgentMessageSentDetail | AgentTurnDetail],
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="unsupported event-detail schema_version"):
        model.from_event_detail(payload)


def test_tool_call_started_future_schema_version_is_rejected_explicitly() -> None:
    with pytest.raises(ValueError, match="unsupported event-detail schema_version"):
        ToolCallStartedDetail.from_event_detail(
            {"schema_version": EVENT_DETAIL_SCHEMA_VERSION + 1}
        )


@pytest.mark.asyncio
async def test_emitted_agent_turn_events_carry_v2_schema_version() -> None:
    observer = ListObserver()
    emitter = Emitter([observer])
    service = SessionService(InMemorySessionStore(), emitter=emitter)
    control = ControlPlane(
        service,
        gate_fn=GateRegistry(
            profile_ref=BUILTIN_NO_GATE_POLICY.profile_ref,
            profile_version=BUILTIN_NO_GATE_POLICY.profile_version,
        ).to_gate_fn(),
    )
    workflow = WorkflowBlueprint(
        name="event-detail-v2",
        nodes=(
            WorkflowNodeSpec(
                key="draft",
                role="writer",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent"},
            ),
        ),
    )
    agent = OrchestratorAgent(
        MockProvider(scripted=[ScriptedTurn(content="draft output")]),
        control,
        workflow,
        emitter=emitter,
    )
    session = await agent.start_session(orchestration=SessionOrchestration.DECLARED)
    await agent.run_session(session.id)

    agent_events = [
        event
        for event in observer.events
        if event.kind
        in {
            ObservationEventKind.AGENT_TURN_STARTED,
            ObservationEventKind.AGENT_TURN_COMPLETED,
            ObservationEventKind.AGENT_MESSAGE_SENT,
        }
    ]
    assert {event.kind for event in agent_events} == {
        ObservationEventKind.AGENT_TURN_STARTED,
        ObservationEventKind.AGENT_TURN_COMPLETED,
        ObservationEventKind.AGENT_MESSAGE_SENT,
    }
    for event in agent_events:
        assert event.detail["schema_version"] == AGENT_EVENT_DETAIL_SCHEMA_VERSION
        for key in _RETIRED_AGENT_KEYS:
            assert key not in event.detail
        if event.kind is ObservationEventKind.AGENT_MESSAGE_SENT:
            parsed_msg = AgentMessageSentDetail.from_event_detail(event.detail)
            assert parsed_msg.content_preview == "draft output"
        else:
            parsed_turn = AgentTurnDetail.from_event_detail(event.detail)
            assert parsed_turn.role == "writer"
