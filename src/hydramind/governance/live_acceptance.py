"""Fail-closed live acceptance observation.

Governance records evidence; it does not manufacture provider, harness or
evaluator identity.  The S1 observer accepts an already-produced
``ExecutionEpisodeOutcome`` and validates its typed structure.  It never runs
the Harness, invokes a tool/provider, applies proposed transitions, or mutates
``RuntimeSession``.

There is deliberately no injected invoker/callback seam in this production
module.  Until a future runtime contract cryptographically or durably binds the
actual provider invocation, harness episode and evaluator record, even a
structurally complete episode remains ``NOT_PROVEN``.  Replay, test transports,
caller labels and synthetic harnesses therefore cannot produce a live report.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from hydramind.governance.acceptance import AcceptanceClass, AcceptanceReport
from hydramind.harness.provider import ProviderRuntimeKind

if TYPE_CHECKING:
    from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
    from hydramind.harness.provider import ModelProvider
    from hydramind.orchestration.execution_harness import (
        ExecutionHarness,
    )
    from hydramind.orchestration.node_episode import NodeEpisodeBinding

PROVIDER_CREDENTIAL_KEYS: tuple[str, ...] = (
    "DEEPSEEK_API_KEY",
    "KIMI_API_KEY",
    "GLM_API_KEY",
)


@dataclass(frozen=True)
class LiveAcceptanceTask:
    """Fixed acceptance task identity and requested evidence class."""

    task_id: str
    task_description: str
    prompt: str = ""
    acceptance_class: AcceptanceClass = AcceptanceClass.LIVE_AGENT
    max_tokens: int = 256
    role: str = "executor"

    def __post_init__(self) -> None:
        if not self.acceptance_class.is_live:
            raise ValueError(
                "LiveAcceptanceTask.acceptance_class must be a live class "
                "(live_agent/live_mas); offline classes use the negative suite"
            )


class LiveAcceptanceProofStatus(StrEnum):
    """Whether the evidence chain can support a live acceptance verdict."""

    PROVEN = "proven"
    NOT_PROVEN = "not_proven"


@dataclass(frozen=True)
class LiveAcceptanceOutcome:
    """Result of observing a possible live acceptance episode."""

    ran: bool
    reason: str
    report: AcceptanceReport | None = None
    proof_status: LiveAcceptanceProofStatus = LiveAcceptanceProofStatus.NOT_PROVEN


def has_provider_credentials(
    env: Mapping[str, str] | None = None,
    *,
    keys: tuple[str, ...] = PROVIDER_CREDENTIAL_KEYS,
) -> bool:
    """Return whether a provider credential is present (preflight, not proof)."""

    source = os.environ if env is None else env
    return any(
        isinstance(source.get(key), str) and bool(str(source.get(key)).strip())
        for key in keys
    )


async def run_live_acceptance(
    task: LiveAcceptanceTask,
    *,
    provider: ModelProvider | None = None,
    harness: ExecutionHarness | None = None,
    request: NodeEpisodeBinding | None = None,
    outcome: ExecutionEpisodeOutcome | None = None,
    env: Mapping[str, str] | None = None,
) -> LiveAcceptanceOutcome:
    """Observe one completed episode and assess its evidence fail-closed.

    The runtime objects are accepted only as evidence inputs. This function
    does not execute the Harness or provider, call Control, apply a proposal,
    or commit the request's session snapshot.
    """

    if not has_provider_credentials(env):
        return _not_proven(
            "not run / not proven (no credentials): set one of "
            f"{', '.join(PROVIDER_CREDENTIAL_KEYS)} to run live "
            f"{task.acceptance_class.value} acceptance"
        )
    if provider is None or harness is None or request is None or outcome is None:
        return _not_proven(
            "not proven: no ExecutionEpisodeOutcome and typed evaluator evidence"
        )

    gap = _structural_evidence_gap(task, provider, harness, request, outcome)
    if gap is not None:
        return _not_proven(gap, ran=True)

    # Structural consistency is not provenance. S1 has no trusted binding that
    # proves this provider instance produced this episode and evaluator record;
    # nominal classes or a caller-supplied trusted flag would recreate the
    # self-attestation bug. Keep live success closed until that binding exists.
    return _not_proven(
        "not proven: provider-to-episode/evaluator provenance binding is absent",
        ran=True,
    )


def _not_proven(reason: str, *, ran: bool = False) -> LiveAcceptanceOutcome:
    return LiveAcceptanceOutcome(
        ran=ran,
        reason=reason,
        report=None,
        proof_status=LiveAcceptanceProofStatus.NOT_PROVEN,
    )


def _structural_evidence_gap(
    task: LiveAcceptanceTask,
    provider: ModelProvider,
    harness: ExecutionHarness,
    request: NodeEpisodeBinding,
    outcome: object,
) -> str | None:
    from hydramind.control.episode_contracts import ExecutionEpisodeOutcome
    from hydramind.orchestration.execution_harness import HydraMindExecutionHarness

    if provider.runtime_kind is not ProviderRuntimeKind.LIVE:
        return (
            "not proven: provider runtime kind is "
            f"{provider.runtime_kind.value!r}, not live"
        )
    if type(harness) is not HydraMindExecutionHarness:
        return "not proven: only the default HydraMindExecutionHarness is accepted"
    if not isinstance(outcome, ExecutionEpisodeOutcome):
        return "not proven: harness did not return ExecutionEpisodeOutcome"
    report = outcome.report
    if request.node_key != task.task_id:
        return "not proven: fixed acceptance task does not match episode request"
    if report.harness_id != harness.name:
        return "not proven: outcome harness identity does not match executed harness"
    if report.node_key != request.node_key:
        return "not proven: outcome node identity does not match episode request"
    if report.execution_id != request.execution_id or report.trace_id != request.trace_id:
        return "not proven: outcome execution/trace identity does not match request"
    if not outcome.model_invocations or any(
        not item.model_id for item in outcome.model_invocations
    ):
        return "not proven: episode has no typed model invocation identity"
    expected_model = provider.resolve_model(request.agent_role)
    if outcome.model_invocations[-1].model_id != expected_model:
        return "not proven: model identity does not match the runtime provider route"
    if not outcome.verifier_evidence:
        return "not proven: episode has no typed evaluator evidence"
    if not outcome.trace_event_refs:
        return "not proven: episode has no trace evidence reference"
    if task.acceptance_class is AcceptanceClass.LIVE_MAS:
        mode = str(request.node_config.get("execution_mode", ""))
        mas_agent = request.node_config.get("mas_agent")
        if (
            mode != "subagent"
            or "mas_team" in request.node_config
            or not isinstance(mas_agent, Mapping)
            or not isinstance(mas_agent.get("id"), str)
            or not mas_agent["id"].strip()
            or not isinstance(mas_agent.get("role"), str)
            or mas_agent["role"] != request.agent_role
        ):
            return "not proven: live-MAS evidence did not execute a subagent DAG episode"
    return None


__all__ = [
    "PROVIDER_CREDENTIAL_KEYS",
    "LiveAcceptanceOutcome",
    "LiveAcceptanceProofStatus",
    "LiveAcceptanceTask",
    "has_provider_credentials",
    "run_live_acceptance",
]
