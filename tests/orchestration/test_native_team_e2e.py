"""DoD-2 capstone: the native_team example runs end-to-end on the unified
session substrate and delivers a VERIFIED FILE ARTIFACT reproducibly OFFLINE.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hydramind.control import InMemorySessionStore, SessionStatus
from hydramind.harness.base import StopReason, ToolCall
from hydramind.observability import Emitter, ListObserver, ObservationEventKind
from hydramind.runtime import run_workflow_file
from hydramind.testing import MockProvider, ScriptedTurn

EXAMPLE_DIR = Path(__file__).resolve().parents[2] / "examples" / "native_team"
WORKFLOW = EXAMPLE_DIR / "workflow.yaml"
FIXTURE = EXAMPLE_DIR / "mock_fixture.json"
ARTIFACT_NAME = "brief.md"


async def _run_example(artifact_root: Path):  # type: ignore[no-untyped-def]
    backend = MockProvider.from_fixture(FIXTURE)
    return await run_workflow_file(
        WORKFLOW,
        provider=backend,
        env_file=None,
        artifact_root=artifact_root,
    )


def _artifact_verifier_passed(session) -> bool:  # type: ignore[no-untyped-def]
    attempt = session.nodes["writer"].latest_attempt()
    if attempt is None:
        return False
    return any(
        result.get("evaluator_ref") == "artifact.exists"
        and result.get("proof_status") == "proven"
        for result in attempt.output.get("_verifier_results", ())
    )


def _default_provider() -> MockProvider:
    return MockProvider(
        scripted=[
            ScriptedTurn(content="research facts"),
            ScriptedTurn(content="analysis insights"),
            ScriptedTurn(
                content="writing brief",
                tool_calls=(
                    ToolCall(
                        id="write-brief",
                        name="artifact.write_text",
                        arguments={
                            "path": "brief.md",
                            "content": "# Default Harness\n\nDeclared pure-DAG pipeline.\n",
                        },
                    ),
                ),
                stop_reason=StopReason.TOOL_USE,
            ),
            ScriptedTurn(content="writer done"),
        ]
    )


def _trace_harness_ids(observer: ListObserver) -> set[str]:
    return {
        str(event.detail["harness_id"])
        for event in observer.events
        if event.kind is ObservationEventKind.EXECUTION_HARNESS_SELECTED
        and "harness_id" in event.detail
    }


@pytest.mark.asyncio
async def test_native_team_example_delivers_verified_artifact_e2e(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "art"
    session = await _run_example(artifact_root)

    assert session.status is SessionStatus.COMPLETED
    artifact_path = artifact_root / ARTIFACT_NAME
    assert artifact_path.exists(), "pipeline did not produce the brief.md artifact"
    assert artifact_path.read_text(encoding="utf-8").strip()
    assert _artifact_verifier_passed(session)

    # All three declared result_nodes appear in summary_output without a TEAM wrapper.
    assert list(session.summary_output.keys()) == ["researcher", "analyst", "writer"]
    writer_attempt = session.nodes["writer"].latest_attempt()
    assert writer_attempt is not None
    assert writer_attempt.admitted_outcome is not None
    assert len(writer_attempt.admitted_outcome.tool_evidence) == 1


@pytest.mark.asyncio
async def test_native_team_example_is_reproducible(tmp_path: Path) -> None:
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"

    session_a = await _run_example(root_a)
    session_b = await _run_example(root_b)

    assert session_a.status is SessionStatus.COMPLETED
    assert session_b.status is SessionStatus.COMPLETED

    artifact_a = (root_a / ARTIFACT_NAME).read_bytes()
    artifact_b = (root_b / ARTIFACT_NAME).read_bytes()
    assert artifact_a == artifact_b
    assert _artifact_verifier_passed(session_a)
    assert _artifact_verifier_passed(session_b)


@pytest.mark.asyncio
async def test_native_team_default_harness_reaches_every_member(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    observer = ListObserver()

    session = await run_workflow_file(
        WORKFLOW,
        provider=_default_provider(),
        env_file=None,
        artifact_root=artifact_root,
        session_store=InMemorySessionStore(),
        emitter=Emitter([observer]),
    )

    assert session.status is SessionStatus.COMPLETED
    assert _artifact_verifier_passed(session)
    assert (artifact_root / ARTIFACT_NAME).exists()
    assert list(session.summary_output.keys()) == ["researcher", "analyst", "writer"]

    for key in ("researcher", "analyst", "writer"):
        attempt = session.nodes[key].latest_attempt()
        assert attempt is not None
        assert attempt.harness_id == "HydraMindExecutionHarness"

    writer_attempt = session.nodes["writer"].latest_attempt()
    assert writer_attempt is not None
    assert writer_attempt.admitted_outcome is not None
    assert len(writer_attempt.admitted_outcome.tool_evidence) == 1
    assert _trace_harness_ids(observer) == {"HydraMindExecutionHarness"}
