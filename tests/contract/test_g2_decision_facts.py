"""G2: one decision form, session decision facts (ADR-0015 D3, ADR-0014 D3a)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hydramind.control import (
    DecisionActorKind,
    DecisionFact,
    Gate,
    GateRoute,
    NodeResolution,
    OrchestratorDecisionKind,
    OrchestratorDecisionTrigger,
    RuntimeSession,
    SessionOrchestration,
    TransitionAuthorization,
    TransitionAuthorizationSource,
    WorkflowBlueprint,
    WorkflowNodeSpec,
)
from hydramind.control.workflow_contract import workflow_blueprint_digest

SRC = Path(__file__).resolve().parents[2] / "src" / "hydramind"
_DIGEST = "sha256:" + "a" * 64
_RETIRED_NAMES = {
    "GateDecision",
    "GateDecisionInput",
    "GateDecisionCommitResult",
    "GateDecisionExecutor",
    "GateDecisionRefusedError",
    "DecisionAction",
    "HUMAN_REPLAN",
    "GATE_DECISION",
    "OrchestratorDecisionFact",
    "OrchestratorDecisionRefusedError",
    "orchestrator_decisions",
    "gate_decision_id",
    "suggested_action",
    "human_decision",
    "resume_session",
    "resume_goal_session",
    "commit_gate_decision",
    "apply_decision",
}


def _human(**overrides: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "actor_kind": DecisionActorKind.HUMAN,
        "actor": "operator",
        "kind": OrchestratorDecisionKind.NO_CHANGE,
        "delta_digest": _DIGEST,
        "result_workflow_digest": "w",
        "gate_id": "gate-1",
        "route": GateRoute.DELIVERY_FAILED_DECLARED,
        "proposal_digest": _DIGEST,
        "node_key": "work",
        "resolution": NodeResolution.REDO,
    }
    fields.update(overrides)
    return fields


def test_gate_record_carries_no_decision() -> None:
    assert set(Gate.model_fields) == {"result", "created_at"}


def test_runtime_session_has_one_decision_collection() -> None:
    assert "decisions" in RuntimeSession.model_fields
    assert "orchestrator_decisions" not in RuntimeSession.model_fields
    assert RuntimeSession.model_config.get("extra") == "forbid"


def test_human_fact_takes_no_round_and_no_trigger() -> None:
    fact = DecisionFact(**_human())  # type: ignore[arg-type]
    assert (fact.round, fact.trigger) == (None, None)

    with pytest.raises(ValidationError, match="no round or trigger"):
        DecisionFact(**_human(round=2))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="no round or trigger"):
        DecisionFact(**_human(trigger=OrchestratorDecisionTrigger.ACCEPTANCE_FAILED))  # type: ignore[arg-type]
    # A human decision is a resolution without a plan change; no new kind exists.
    with pytest.raises(ValidationError, match="resolution without a plan change"):
        DecisionFact(**_human(kind=OrchestratorDecisionKind.REVISE))  # type: ignore[arg-type]


def test_orchestrator_fact_requires_round_and_trigger() -> None:
    with pytest.raises(ValidationError, match="requires round and trigger"):
        DecisionFact(**_human(actor_kind=DecisionActorKind.ORCHESTRATOR))  # type: ignore[arg-type]
    fact = DecisionFact(
        **_human(  # type: ignore[arg-type]
            actor_kind=DecisionActorKind.ORCHESTRATOR,
            actor="orchestrator",
            round=2,
            trigger=OrchestratorDecisionTrigger.ACCEPTANCE_FAILED,
            route=GateRoute.DELIVERY_FAILED_AUTONOMOUS,
        )
    )
    assert fact.round == 2


@pytest.mark.parametrize("missing", ["gate_id", "route", "proposal_digest", "node_key"])
def test_resolution_fact_names_its_whole_stop(missing: str) -> None:
    with pytest.raises(ValidationError, match="names its gate, route, proposal and node"):
        DecisionFact(**_human(**{missing: None}))  # type: ignore[arg-type]


def test_only_an_accept_fact_names_accepted_checks() -> None:
    with pytest.raises(ValidationError, match="only an accept"):
        DecisionFact(**_human(accepted_checks=("check",)))  # type: ignore[arg-type]
    DecisionFact(
        **_human(resolution=NodeResolution.ACCEPT, accepted_checks=("check",))  # type: ignore[arg-type]
    )


def test_authorization_sources_are_gate_result_or_decision() -> None:
    assert {item.value for item in TransitionAuthorizationSource} == {"gate_result", "decision"}
    node = {
        "session_id": "s",
        "proposal_digest": _DIGEST,
        "gate_result_id": "gate-1",
        "node_key": "work",
        "execution_id": "exec-1",
        "outcome_digest": _DIGEST,
    }
    with pytest.raises(ValidationError, match="requires decision_id"):
        TransitionAuthorization(source=TransitionAuthorizationSource.DECISION, **node)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="cannot reference a decision"):
        TransitionAuthorization(
            source=TransitionAuthorizationSource.GATE_RESULT,
            decision_id="dec-1",
            **node,  # type: ignore[arg-type]
        )


def test_retired_decision_names_are_absent_from_src() -> None:
    violations: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Name):
                names.append(node.id)
            elif isinstance(node, ast.Attribute):
                names.append(node.attr)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                names.append(node.name)
            elif isinstance(node, ast.alias):
                names.append(node.name.rsplit(".", 1)[-1])
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.append(node.target.id)
            for name in names:
                if name in _RETIRED_NAMES:
                    violations.append(f"{path.relative_to(SRC)}:{node.lineno} {name}")
    assert violations == []


def _stored_session_payload() -> dict[str, object]:
    blueprint = WorkflowBlueprint(name="w", nodes=(WorkflowNodeSpec(key="work", role="writer"),))
    session = RuntimeSession(
        runtime_format="node-execution-1",
        orchestration=SessionOrchestration.DECLARED,
        workflow_name="w",
        workflow_blueprint=blueprint,
        workflow_digest=workflow_blueprint_digest(blueprint),
    )
    payload: dict[str, object] = json.loads(session.model_dump_json())
    return payload


@pytest.mark.parametrize(
    "legacy",
    [
        {"orchestrator_decisions": []},
        {"orchestrator_decisions": [{"actor": "orchestrator", "round": 1}]},
    ],
)
def test_pre_g2_session_payload_fails_to_load_instead_of_dropping_decisions(
    legacy: dict[str, object],
) -> None:
    # Negative 14: a pre-G2 session is refused at load, never silently degraded.
    # The sqlite store loads with model_validate_json (control/store.py).
    payload = _stored_session_payload()
    RuntimeSession.model_validate_json(json.dumps(payload))
    payload.update(legacy)
    with pytest.raises(ValidationError, match="orchestrator_decisions"):
        RuntimeSession.model_validate_json(json.dumps(payload))


def test_pre_g2_gate_and_authorization_payloads_fail_to_load() -> None:
    with pytest.raises(ValidationError, match="decision"):
        Gate.model_validate({"result": {}, "decision": {"id": "dec-1"}})
    with pytest.raises(ValidationError, match="source"):
        TransitionAuthorization.model_validate(
            {
                "source": "gate_decision",
                "session_id": "s",
                "proposal_digest": _DIGEST,
                "gate_result_id": "gate-1",
                "node_key": "work",
                "execution_id": "exec-1",
                "outcome_digest": _DIGEST,
                "decision_id": "dec-1",
            }
        )
    with pytest.raises(ValidationError, match="gate_decision_id"):
        TransitionAuthorization.model_validate(
            {
                "source": "decision",
                "session_id": "s",
                "proposal_digest": _DIGEST,
                "gate_result_id": "gate-1",
                "node_key": "work",
                "execution_id": "exec-1",
                "outcome_digest": _DIGEST,
                "gate_decision_id": "dec-1",
            }
        )
