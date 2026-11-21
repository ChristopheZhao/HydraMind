"""M3-RETIRE verification (Z1-Z4 / P26-P27): format cutover, TEAM retirement, v2 events."""

from __future__ import annotations

import inspect
import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from hydramind.control import (
    BUILTIN_NO_GATE_POLICY,
    InMemorySessionStore,
    RuntimeSession,
    SessionOrchestration,
    SessionService,
    SqliteSessionStore,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.workflow_contract import (
    NodeExecutionMode,
    WorkflowAdmissionError,
    validate_workflow_blueprint,
    workflow_blueprint_digest,
)
from hydramind.mas import AgentSpec, TeamSpec
from hydramind.observability.event_details import (
    AGENT_EVENT_DETAIL_SCHEMA_VERSION,
    EVENT_DETAIL_SCHEMA_VERSION,
    AgentMessageSentDetail,
    AgentTurnDetail,
    ToolCallStartedDetail,
)
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.planning_contracts import PlanTaskSpec


def _minimal_blueprint() -> WorkflowBlueprint:
    return WorkflowBlueprint(
        name="retire-check",
        nodes=(
            WorkflowNodeSpec(
                key="work",
                role="executor",
                gate_policy=BUILTIN_NO_GATE_POLICY,
                config={"execution_mode": "subagent", "tools": []},
            ),
        ),
    )


# ---- Z1 / P27: RuntimeSession.runtime_format required, no default, fail-closed ----


@pytest.mark.asyncio
async def test_m3_storage_format_boundary_requires_runtime_format_and_rejects_legacy_payloads(
    tmp_path: Path,
) -> None:
    """P27: new sessions persist runtime_format='node-execution-1'; legacy payloads fail closed."""

    assert "durable_interactions" not in RuntimeSession.model_fields
    assert RuntimeSession.model_fields["runtime_format"].is_required()

    db_path = tmp_path / "m3_format.sqlite"
    store = SqliteSessionStore(db_path)
    service = SessionService(store)
    created = await service.create_session(
        _minimal_blueprint(),
        orchestration=SessionOrchestration.DECLARED,
    )
    assert created.runtime_format == "node-execution-1"

    reloaded = await SqliteSessionStore(db_path).get(created.id)
    assert reloaded is not None
    assert reloaded.runtime_format == "node-execution-1"

    raw_payload = json.loads(created.model_dump_json())
    assert raw_payload["runtime_format"] == "node-execution-1"
    assert "durable_interactions" not in raw_payload

    # Legacy payload missing runtime_format fails closed (no silent defaulting).
    missing_format = dict(raw_payload)
    missing_format.pop("runtime_format")
    with pytest.raises(ValidationError, match="runtime_format"):
        RuntimeSession.model_validate_json(json.dumps(missing_format))

    # Legacy payload carrying durable_interactions fails closed even with runtime_format.
    legacy_with_interactions = {**raw_payload, "durable_interactions": {}}
    with pytest.raises(ValidationError, match="durable_interactions"):
        RuntimeSession.model_validate_json(json.dumps(legacy_with_interactions))

    # Unknown runtime_format fails closed.
    wrong_format = {**raw_payload, "runtime_format": "legacy-v0"}
    with pytest.raises(ValidationError, match="runtime_format"):
        RuntimeSession.model_validate_json(json.dumps(wrong_format))

    # Persisted legacy row in SQLite fails closed on read without mutating the row.
    legacy_id = "sess-legacy-row"
    legacy_row_json = json.dumps({**missing_format, "id": legacy_id, "durable_interactions": {}})
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO runtime_sessions "
            "(id, workflow_name, workflow_version, status, updated_at, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (legacy_id, "storage-boundary", "1", "queued", "2026-11-08T00:00:00+00:00", legacy_row_json),
        )
        conn.commit()
    with pytest.raises(ValidationError):
        await SqliteSessionStore(db_path).get(legacy_id)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT payload_json FROM runtime_sessions WHERE id = ?",
            (legacy_id,),
        ).fetchone()
    assert row is not None and row[0] == legacy_row_json


# ---- Z2 / Z3 / P26: TEAM execution & child 120s lease timer retired ----


@pytest.mark.asyncio
async def test_m3_retired_team_mode_and_mas_team_are_refused_with_zero_writes() -> None:
    """P26: NodeExecutionMode.TEAM and mas_team are refused across all admission surfaces."""

    assert tuple(mode.value for mode in NodeExecutionMode) == ("direct", "subagent")

    team = TeamSpec(
        id="retired-team",
        members=(AgentSpec(id="m1", role="researcher"),),
        protocol={"orchestration": "declared", "mode": "team", "topology": "pipeline"},
    )
    store = InMemorySessionStore()
    service = SessionService(store)

    for bad_config in (
        {"execution_mode": "team"},
        {"execution_mode": "subagent", "mas_team": team.model_dump(mode="json")},
        {"execution_mode": "team", "mas_team": team.model_dump(mode="json")},
    ):
        bp = WorkflowBlueprint(
            name="bad-team",
            nodes=(
                WorkflowNodeSpec(
                    key="n1",
                    role="coordinator",
                    gate_policy=BUILTIN_NO_GATE_POLICY,
                    config=bad_config,
                ),
            ),
        )
        with pytest.raises(WorkflowAdmissionError):
            validate_workflow_blueprint(bp)
        with pytest.raises(WorkflowAdmissionError):
            await service.create_session(bp, orchestration=SessionOrchestration.DECLARED)
    assert await store.all_ids() == []

    # PlanTaskSpec also refuses TEAM conversion with zero writes.
    team_task = PlanTaskSpec(key="t1", role="coordinator", team=team)
    with pytest.raises(WorkflowAdmissionError, match="TEAM execution is retired"):
        team_task.to_workflow_node()

    # Single host lease only: internal child_lease_ttl_seconds timer is retired.
    params = inspect.signature(AgentExecutionRuntime).parameters
    assert "child_lease_ttl_seconds" not in params
    assert "child_lease_heartbeat_interval_seconds" not in params
    assert not hasattr(AgentExecutionRuntime, "invoke_child_episode")


# ---- Z4: Agent event details strict v2; ToolCallStartedDetail remains v1 ----


def test_m3_agent_event_details_are_strict_v2_while_tool_detail_stays_v1() -> None:
    assert AGENT_EVENT_DETAIL_SCHEMA_VERSION == 2
    assert EVENT_DETAIL_SCHEMA_VERSION == 1

    retired_keys = ("interaction_id", "turn_index", "team_id", "topology", "workspace_id")
    for model in (AgentTurnDetail, AgentMessageSentDetail):
        for key in retired_keys:
            assert key not in model.model_fields
        valid = model.from_event_detail(
            {"schema_version": 2, "role": "writer", "assignment_id": "asgn-1"}
        )
        assert valid.schema_version == 2
        assert valid.role == "writer"
        assert valid.assignment_id == "asgn-1"
        for bad_payload in (
            {"role": "writer"},  # missing schema_version
            {"schema_version": 1, "role": "writer"},  # legacy v1
            {"schema_version": 3, "role": "writer"},  # unsupported future v3
        ):
            with pytest.raises(ValueError, match="unsupported event-detail schema_version"):
                model.from_event_detail(bad_payload)

    # ToolCallStartedDetail stays on schema_version=1.
    tool = ToolCallStartedDetail.from_event_detail(
        {"schema_version": 1, "tool_name": "artifact.write_text", "round": 0, "tool_call_id": "c1"}
    )
    assert tool.schema_version == 1
    assert tool.tool_name == "artifact.write_text"
    with pytest.raises(ValueError, match="unsupported event-detail schema_version"):
        ToolCallStartedDetail.from_event_detail({"schema_version": 2, "tool_name": "x"})

    # Keep workflow_blueprint_digest exercised cleanly.
    assert len(workflow_blueprint_digest(_minimal_blueprint())) == 64
