"""Side-effect-free gate evaluation for one validated episode outcome."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from hydramind.control.episode_checks import mandatory_episode_checks
from hydramind.control.episode_contracts import (
    ExecutionEpisodeOutcome,
    SessionTransitionProposal,
)
from hydramind.control.gate_contracts import (
    BUILTIN_SESSION_TRANSITION_POLICY,
    SESSION_TRANSITION_CONTRACT,
    CheckCategory,
    CheckStatus,
    EpisodeGateSubject,
    GateDisposition,
    GateEvaluatorResult,
    GateResult,
    SafetyHalt,
    SessionGateSubject,
    canonical_contract_digest,
    gate_profile_digest,
)
from hydramind.control.models import NodeState, RuntimeSession

GateFn = Callable[
    [RuntimeSession, NodeState, ExecutionEpisodeOutcome],
    Awaitable[GateResult],
]
"""Every validated episode proposal produces one immutable GateResult."""


async def evaluate_gate_result(
    gate_fn: GateFn | None,
    session: RuntimeSession,
    node: NodeState,
    outcome: ExecutionEpisodeOutcome,
) -> GateResult:
    """Evaluate the configured gate without applying or persisting a transition."""

    result = (
        _missing_gate_callable_result(session, node, outcome)
        if gate_fn is None else await gate_fn(session, node, outcome)
    )
    required = mandatory_episode_checks(session, node.key, outcome)
    if not required:
        return result
    names = {item.evaluator_ref for item in required}
    facts = tuple(item for item in result.evaluator_results if item.evaluator_ref not in names) + required
    consumed_ids = {ref for item in facts for ref in item.consumed_verifier_result_ids}
    evidence = {item.result_id: item for item in (*result.consumed_verifier_evidence, *outcome.verifier_evidence)}
    return GateResult.model_validate({
        **result.model_dump(), "evaluator_results": facts,
        "consumed_verifier_evidence": tuple(evidence[key] for key in sorted(consumed_ids)),
        "disposition": GateDisposition.SAFETY_HALT, "authorized_proposal_digest": None,
        "safety_halt": SafetyHalt(
            session_id=session.id, node_key=node.key, execution_id=outcome.execution_id,
            outcome_digest=outcome.canonical_digest(),
            original_proposal_digest=outcome.proposed_transitions[0].canonical_digest(),
        ),
    })


def evaluate_session_transition_gate(
    proposal: SessionTransitionProposal,
) -> GateResult:
    """Authorize a prevalidated DAG-exhausted proposal with an explicit gate."""

    contract_ref, contract_version = SESSION_TRANSITION_CONTRACT
    evaluator_result = GateEvaluatorResult(
        evaluator_ref="session_transition_integrity",
        contract_ref=contract_ref,
        contract_version=contract_version,
        contract_digest=canonical_contract_digest(
            {"ref": contract_ref, "version": contract_version}
        ),
        category=CheckCategory.LEGALITY,
        status=CheckStatus.PASSED,
        evidence_refs=tuple(
            item.transition_authorization_digest
            for item in proposal.committed_nodes
        ),
        reason_code="session_transition_evidence_complete",
    )
    proposal_digest = proposal.canonical_digest()
    return GateResult(
        subject=SessionGateSubject(
            session_id=proposal.session_id,
            proposal=proposal,
        ),
        proposal_digest=proposal_digest,
        gate_policy=BUILTIN_SESSION_TRANSITION_POLICY,
        gate_profile_ref=BUILTIN_SESSION_TRANSITION_POLICY.profile_ref,
        gate_profile_version=BUILTIN_SESSION_TRANSITION_POLICY.profile_version,
        gate_profile_digest=BUILTIN_SESSION_TRANSITION_POLICY.profile_digest,
        evaluator_results=(evaluator_result,),
        disposition=GateDisposition.AUTHORIZE_PROPOSAL,
        authorized_proposal_digest=proposal_digest,
    )


_MISSING_GATE_CONTRACT_REF = "hydramind.gate.missing_callable"
_MISSING_GATE_CONTRACT_VERSION = "1"
_MISSING_GATE_PROFILE_REF = "hydramind.gate-profile.missing_callable"
_MISSING_GATE_PROFILE_VERSION = "1"


def _missing_gate_callable_result(
    session: RuntimeSession,
    node: NodeState,
    outcome: ExecutionEpisodeOutcome,
) -> GateResult:
    contract_digest = canonical_contract_digest(
        {
            "ref": _MISSING_GATE_CONTRACT_REF,
            "version": _MISSING_GATE_CONTRACT_VERSION,
        }
    )
    profile_digest = gate_profile_digest(
        profile_ref=_MISSING_GATE_PROFILE_REF,
        profile_version=_MISSING_GATE_PROFILE_VERSION,
        contract_refs=((_MISSING_GATE_CONTRACT_REF, _MISSING_GATE_CONTRACT_VERSION),),
    )
    evaluator_result = GateEvaluatorResult(
        evaluator_ref="missing_gate_callable",
        contract_ref=_MISSING_GATE_CONTRACT_REF,
        contract_version=_MISSING_GATE_CONTRACT_VERSION,
        contract_digest=contract_digest,
        category=CheckCategory.LEGALITY,
        status=CheckStatus.UNVERIFIABLE,
        reason_code="gate_callable_missing",
    )
    proposal = outcome.proposed_transitions[0]
    proposal_digest = proposal.canonical_digest()
    outcome_digest = outcome.canonical_digest()
    return GateResult(
        subject=EpisodeGateSubject(
            session_id=session.id,
            node_key=node.key,
            execution_id=outcome.execution_id,
            trace_id=outcome.trace_id,
            outcome_digest=outcome_digest,
            proposal=proposal,
        ),
        proposal_digest=proposal_digest,
        gate_policy=session.workflow_blueprint.node_spec(node.key).gate_policy,
        gate_profile_ref=_MISSING_GATE_PROFILE_REF,
        gate_profile_version=_MISSING_GATE_PROFILE_VERSION,
        gate_profile_digest=profile_digest,
        evaluator_results=(evaluator_result,),
        disposition=GateDisposition.SAFETY_HALT,
        safety_halt=SafetyHalt(
            session_id=session.id,
            node_key=node.key,
            execution_id=outcome.execution_id,
            outcome_digest=outcome_digest,
            original_proposal_digest=proposal_digest,
        ),
    )


__all__ = [
    "GateFn",
    "evaluate_gate_result",
    "evaluate_session_transition_gate",
]
