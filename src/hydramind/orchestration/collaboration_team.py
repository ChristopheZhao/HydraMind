"""Native MAS team execution for orchestration collaboration."""

from __future__ import annotations

from typing import Any

from hydramind.control.interaction_state import (
    DurableInteraction,
    TurnStatus,
    durable_interaction_id,
)
from hydramind.harness.base import ModelHint
from hydramind.mas import (
    ORCHESTRATOR_ACTOR_ID,
    AgentSpec,
    TeamSpec,
    require_executed_team,
)
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
from hydramind.orchestration.builtin_prompts import render_orchestrator_instructions
from hydramind.orchestration.collaboration_contracts import (
    CollaborationExecutionRequest,
    CollaborationInvocationResult,
    DurableInteractionRecorder,
    InteractionLogRecorderFn,
    TraceEmitterFn,
)
from hydramind.orchestration.collaboration_events import NativeTeamEventEmitter
from hydramind.orchestration.collaboration_interaction import (
    member_result_from_durable,
    team_invocation_result,
    team_member_content,
    team_typed_outcome,
)
from hydramind.orchestration.collaboration_logging import NativeTeamInteractionLogger
from hydramind.orchestration.collaboration_member import NativeTeamMemberRunner
from hydramind.orchestration.collaboration_runtime import (
    NativeTeamInteractionRuntime,
)
from hydramind.orchestration.coordination_projection import (
    project_coordination_decision_from_outcome,
)


class NativeTeamExecutor:
    """Executes first-class ``TeamSpec`` collaboration nodes."""

    def __init__(
        self,
        *,
        execution: AgentExecutionRuntime,
        model_hint: ModelHint,
        emit_trace: TraceEmitterFn,
        record_interaction_event: InteractionLogRecorderFn | None = None,
        durable_recorder: DurableInteractionRecorder | None = None,
    ) -> None:
        self._events = NativeTeamEventEmitter(
            model_hint=model_hint,
            emit_trace=emit_trace,
        )
        self._member_runner = NativeTeamMemberRunner(
            execution=execution,
        )
        self._interaction_log = NativeTeamInteractionLogger(record_interaction_event)
        # Authoritative durable interaction state seam (S5a). Distinct from the
        # preview projection above: records full-content turns/messages + the
        # typed protocol outcome through the control boundary as the team runs.
        # Record-only — no scheduling/turn-selection change.
        self._durable = durable_recorder

    async def invoke(
        self,
        request: CollaborationExecutionRequest,
    ) -> CollaborationInvocationResult:
        team = _team_spec_from_config(request.node_config)
        require_executed_team(team)
        orchestrator = _orchestrator_for(team, request)
        await self._events.invocation_started(request=request, team=team)
        # WHO acts next is the protocol's verdict (``mas.protocol_semantics``,
        # asked by the runtime once per step, re-checked by Control at admission).
        # Declared orchestration runs BROADCAST/PIPELINE over the roster.
        # Autonomous orchestration (ADR-0013): the session orchestrator's OWN
        # episode (``ORCHESTRATOR_ACTOR_ID``, the node's role + instructions +
        # the built-in coordination prompt) assigns one sub-agent at a time and
        # concludes; a sub-agent reads only its assign and the relayed refs and
        # returns to the orchestrator. No decision -> Control rejects with zero
        # writes and the interaction FAILS; nothing is defaulted or fabricated.
        # Resume (S5b): the durable interaction belongs to the NODE, so a fresh
        # attempt reloads the committed facts and the same functions resolve the
        # exact pending operation instead of replaying the node.
        interaction_id = durable_interaction_id(request.session_id, request.node_key)
        resume_from = await self._resumable_interaction(request)
        results: list[dict[str, Any]] = []
        if resume_from is not None:
            runtime = NativeTeamInteractionRuntime.seed_from_durable(
                team=team,
                interaction=resume_from,
                orchestrator=orchestrator,
            )
            results = self._prior_results_from_durable(runtime, resume_from)
        else:
            runtime = NativeTeamInteractionRuntime(
                team=team,
                interaction_id=interaction_id,
                orchestrator=orchestrator,
            )
        await self._interaction_log.interaction_started(
            request=request,
            team=team,
            interaction_id=runtime.interaction_id,
            workspace_id=runtime.workspace_id,
        )
        if self._durable is not None and resume_from is not None:
            await self._durable.mark_interaction_resumed(
                request.session_id,
                interaction_id=runtime.interaction_id,
                recovered_from_turn_index=runtime.completed_turn_count,
            )
        try:
            scheduled_turn = runtime.next_turn()
            while scheduled_turn is not None:
                member = scheduled_turn.actor
                turn_detail = scheduled_turn.turn_detail
                turn_index = int(turn_detail["turn_index"])
                # First-class per-turn observability (ADR-0007): the team interaction is
                # visible at agent granularity instead of a single MODEL_INVOKE. These are
                # additive ``emit_trace`` calls through the existing seam — no RuntimeSession
                # mutation (observe-only).
                if scheduled_turn.is_orchestrator_turn:
                    await self._events.orchestrator_handoff(
                        request=request,
                        actor=member.id,
                        turn_detail=turn_detail,
                    )
                await self._events.turn_started(
                    request=request,
                    actor=member.id,
                    turn_detail=turn_detail,
                )
                await self._interaction_log.turn_started(
                    request=request,
                    team=team,
                    interaction_id=runtime.interaction_id,
                    workspace_id=runtime.workspace_id,
                    actor=member.id,
                    turn_index=turn_index,
                    detail=turn_detail,
                )
                member_turn = await self._member_runner.run(
                    member=member,
                    team=team,
                    request=request,
                    interaction_id=runtime.interaction_id,
                    turn_index=turn_index,
                    available_tools=request.tools,
                    seed_messages=scheduled_turn.seed_messages,
                    # Orchestrator turns carry their typed decision into the
                    # same Control commit as the turn (WP2a, contract §2 B).
                    decision_projection=(
                        project_coordination_decision_from_outcome
                        if scheduled_turn.is_orchestrator_turn
                        else None
                    ),
                )
                member_result = member_turn.payload
                results.append(member_result)
                member_content = team_member_content(member_result)
                await self._events.turn_completed(
                    request=request,
                    actor=member.id,
                    turn_detail=turn_detail,
                    member_result=member_result,
                )
                await self._interaction_log.turn_completed(
                    request=request,
                    team=team,
                    interaction_id=runtime.interaction_id,
                    workspace_id=runtime.workspace_id,
                    actor=member.id,
                    turn_index=turn_index,
                    member_result=member_result,
                    detail=turn_detail,
                )
                await self._events.message_sent(
                    request=request,
                    actor=member.id,
                    turn_detail=turn_detail,
                    content=member_content,
                )
                await self._interaction_log.message_sent(
                    request=request,
                    team=team,
                    interaction_id=runtime.interaction_id,
                    workspace_id=runtime.workspace_id,
                    actor=member.id,
                    turn_index=turn_index,
                    content=member_content,
                    detail=turn_detail,
                )
                runtime.record_message(
                    scheduled_turn=scheduled_turn,
                    content=member_content,
                )
                scheduled_turn = runtime.next_turn()
            # The typed outcome is computed ONCE from the committed facts (the
            # conclude message the protocol names, WP4a) and is both the wire
            # aggregation and the durable record.
            protocol_outcome = team_typed_outcome(team, runtime.facts)
            invocation = team_invocation_result(
                team=team,
                orchestrator_role=request.agent_role,
                results=results,
                protocol_outcome=protocol_outcome,
            )
            # The durable commit is the authoritative completion fact and it is
            # Control's last chance to reject the aggregate (a forged or
            # unsupported outcome).
            # It therefore sits INSIDE the failure path: any rejection lands the
            # durable interaction in FAILED through the same seam as a member
            # failure, and the original exception keeps propagating unchanged
            # (PLAN-20260809-001 WP1 group C). Completion is only announced
            # after Control has accepted the result.
            if self._durable is not None:
                await self._durable.commit_interaction_result(
                    request.session_id,
                    interaction_id=runtime.interaction_id,
                    execution_id=request.execution_id,
                    coordinator=protocol_outcome,
                )
        except Exception as exc:
            await self._interaction_log.interaction_failed(
                request=request,
                team=team,
                interaction_id=runtime.interaction_id,
                workspace_id=runtime.workspace_id,
                error=exc,
            )
            if self._durable is not None:
                try:
                    await self._durable.fail_interaction(
                        request.session_id,
                        interaction_id=runtime.interaction_id,
                        error=str(exc),
                    )
                except KeyError:
                    # Rejected before the durable aggregate existed (an admission
                    # conflict at the first claim, G-01/G-02): there is nothing to
                    # mark FAILED, and the conflict error below is the truth (WP4d).
                    pass
            raise
        await self._events.invocation_completed(
            request=request,
            team=team,
            invocation=invocation,
        )
        await self._interaction_log.interaction_completed(
            request=request,
            team=team,
            interaction_id=runtime.interaction_id,
            workspace_id=runtime.workspace_id,
            invocation=invocation,
        )
        return CollaborationInvocationResult(
            invocation=invocation,
            model_invocations=(),
            tool_evidence=(),
        )

    async def _resumable_interaction(
        self,
        request: CollaborationExecutionRequest,
    ) -> DurableInteraction | None:
        """Return the prior in-progress durable interaction to resume, if any."""

        if self._durable is None:
            return None
        return await self._durable.find_resumable_interaction(
            request.session_id, request.node_key
        )

    @staticmethod
    def _prior_results_from_durable(
        runtime: NativeTeamInteractionRuntime,
        interaction: DurableInteraction,
    ) -> list[dict[str, Any]]:
        """Rebuild actor results for COMPLETED durable turns (no re-run).

        These feed aggregation / typed-outcome so the resumed interaction still
        produces an outcome over ALL turns. The completed turns are NOT re-run —
        their authoritative content is read from durable state.
        """

        content_by_turn = {
            message.turn_index: message.content for message in interaction.messages
        }
        results: list[dict[str, Any]] = []
        for turn in sorted(interaction.turns, key=lambda t: t.turn_index):
            if turn.status is not TurnStatus.COMPLETED:
                continue
            results.append(
                member_result_from_durable(
                    agent_id=turn.agent_id,
                    role=runtime.actor_role(turn.agent_id),
                    content=content_by_turn.get(turn.turn_index, ""),
                )
            )
        return results


def _orchestrator_for(
    team: TeamSpec, request: CollaborationExecutionRequest
) -> AgentSpec | None:
    """The hub's actor spec (ADR-0013): the node's role + instructions + coordination prompt."""

    if team.protocol.orchestration != "autonomous":
        return None
    return AgentSpec(
        id=ORCHESTRATOR_ACTOR_ID,
        role=request.agent_role,
        instructions=render_orchestrator_instructions(request.system, team),
    )


def _team_spec_from_config(node_config: dict[str, Any]) -> TeamSpec:
    raw = node_config.get("mas_team")
    if raw is None:
        raise RuntimeError("team execution requires config.mas_team")
    try:
        return TeamSpec.model_validate(raw)
    except ValueError as exc:
        raise RuntimeError(f"invalid native MAS team config: {exc}") from exc


__all__ = ["NativeTeamExecutor"]
