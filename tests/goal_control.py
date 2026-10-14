"""Shared explicit assembly for goal-capable control tests."""

from __future__ import annotations

import json

from hydramind.control import (
    BUILTIN_REQUIRED_GATE_POLICY,
    CheckStatus,
    EffectiveExecutionProfile,
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    InMemorySessionStore,
    NodeState,
    RuntimeSession,
    SessionService,
    SessionStore,
)
from hydramind.gating import GateRegistry, VerifierFeedbackEvaluator
from hydramind.observability import Emitter
from hydramind.orchestration.planning_contracts import (
    validate_goal_workflow_proposal,
)
from hydramind.orchestration.prompts import PromptLibrary

# Test-supplied decision budget (ADR-0014 D7: src carries no default).
GOAL_MAX_DECISION_ROUNDS = 4
GOAL_DECISION_ROUNDS_THRESHOLD = 0
GOAL_BUDGET = {
    "max_decision_rounds": GOAL_MAX_DECISION_ROUNDS,
    "decision_rounds_threshold": GOAL_DECISION_ROUNDS_THRESHOLD,
}
GOAL_BUDGET_CLI_ARGS = [
    "--max-decision-rounds",
    str(GOAL_MAX_DECISION_ROUNDS),
    "--decision-rounds-threshold",
    str(GOAL_DECISION_ROUNDS_THRESHOLD),
]
def orchestrator_complete_content(*result_nodes: str) -> str:
    """The orchestrator's explicit completion naming its result nodes (ADR-0014 D1)."""

    return json.dumps(
        {"rationale": "all tasks done", "complete": True, "result_nodes": list(result_nodes)}
    )


ORCHESTRATOR_COMPLETE_CONTENT = orchestrator_complete_content("work")


def goal_execution_profile() -> EffectiveExecutionProfile:
    return EffectiveExecutionProfile(
        external_prompt_identity=PromptLibrary().canonical_identity(),
        enable_episodic_memory=False,
        enable_agent_memory=False,
        memory_store_kind=None,
        memory_store_path=None,
        max_tool_rounds=4,
        max_decision_rounds=GOAL_MAX_DECISION_ROUNDS,
        decision_rounds_threshold=GOAL_DECISION_ROUNDS_THRESHOLD,
    )


def goal_session_service(
    store: SessionStore | None = None,
    *,
    emitter: Emitter | None = None,
) -> SessionService:
    return SessionService(
        store or InMemorySessionStore(),
        emitter=emitter,
        goal_workflow_admission=validate_goal_workflow_proposal,
    )


class FirstAttemptHumanReviewEvaluator(VerifierFeedbackEvaluator):
    """Builtin verifier-feedback slot that is unverifiable on a first attempt.

    An unverifiable fact routes to a human (ADR-0015 R2), never to the
    orchestrator, so the node waits at AWAIT_GATE for an operator.
    """

    def __init__(self, node_key: str) -> None:
        super().__init__()
        self._node_key = node_key

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        result = await super().evaluate(session, node, outcome)
        if (
            result is None
            or result.status is not CheckStatus.PASSED
            or node.key != self._node_key
            or len(node.attempts) > 1
        ):
            return result
        return result.model_copy(
            update={
                "status": CheckStatus.UNVERIFIABLE,
                "reason_code": "human_review_required",
                "feedback": (
                    FeedbackRecord(
                        source="human_review",
                        message="human review required",
                        target_node_key=node.key,
                    ),
                ),
            }
        )


def verifier_gate_fn():  # type: ignore[no-untyped-def]
    return GateRegistry(
        [VerifierFeedbackEvaluator()],
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()


def human_review_gate_fn(node_key: str):  # type: ignore[no-untyped-def]
    return GateRegistry(
        [FirstAttemptHumanReviewEvaluator(node_key)],
        profile_ref=BUILTIN_REQUIRED_GATE_POLICY.profile_ref,
        profile_version=BUILTIN_REQUIRED_GATE_POLICY.profile_version,
    ).to_gate_fn()


__all__ = [
    "GOAL_BUDGET",
    "GOAL_BUDGET_CLI_ARGS",
    "GOAL_DECISION_ROUNDS_THRESHOLD",
    "GOAL_MAX_DECISION_ROUNDS",
    "ORCHESTRATOR_COMPLETE_CONTENT",
    "FirstAttemptHumanReviewEvaluator",
    "goal_execution_profile",
    "goal_session_service",
    "human_review_gate_fn",
    "orchestrator_complete_content",
    "verifier_gate_fn",
]
