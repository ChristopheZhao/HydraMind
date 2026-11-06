"""Native MAS team execution for orchestration collaboration."""

from __future__ import annotations

from typing import Any

from hydramind.control.execution_authority import require_node_execution_authority
from hydramind.control.interaction_state import (
    DurableInteraction,
    TurnStatus,
    durable_interaction_id,
)
from hydramind.harness.base import ModelHint
from hydramind.mas import (
    TeamSpec,
    require_executed_team,
)
from hydramind.orchestration.agent_execution import AgentExecutionRuntime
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
from hydramind.orchestration.execution_harness import ChildExecutionRefusedError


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
        self._execution = execution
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
        session = await self._execution.control.service.get_session(request.session_id)
        require_node_execution_authority(session, request.node_key)
        if request.node_config != session.workflow_blueprint.node_spec(request.node_key).config:
            raise RuntimeError("team configuration differs from the admitted workflow")
        team = _team_spec_from_config(request.node_config)
        require_executed_team(team)
        await self._events.invocation_started(request=request, team=team)
        # Only declared mechanical TEAM recipes remain executable. Session main
        # owns autonomous assignment/revision; old protocol facts remain readable.
        interaction_id = durable_interaction_id(
            request.session_id, request.node_key, request.assignment_id,
        )
        resume_from = await self._resumable_interaction(request)
        results: list[dict[str, Any]] = []
        if resume_from is not None:
            runtime = NativeTeamInteractionRuntime.seed_from_durable(
                team=team,
                interaction=resume_from,
                orchestrator=None,
            )
            results = self._prior_results_from_durable(runtime, resume_from)
        else:
            runtime = NativeTeamInteractionRuntime(
                team=team,
                interaction_id=interaction_id,
                orchestrator=None,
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
            # unsupported outcome). Completion is only announced after Control
            # has accepted the result.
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
            # Only a refusal Control already recorded fails the interaction. A
            # runtime error leaves it RUNNING: the aborted attempt is a crash,
            # and the next attempt resumes from the committed turns (S5b).
            if self._durable is not None and isinstance(exc, ChildExecutionRefusedError):
                await self._durable.fail_interaction(
                    request.session_id,
                    interaction_id=runtime.interaction_id,
                    error=str(exc),
                )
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
            request.session_id, request.node_key, execution_id=request.execution_id,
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


def _team_spec_from_config(node_config: dict[str, Any]) -> TeamSpec:
    raw = node_config.get("mas_team")
    if raw is None:
        raise RuntimeError("team execution requires config.mas_team")
    try:
        return TeamSpec.model_validate(raw)
    except ValueError as exc:
        raise RuntimeError(f"invalid native MAS team config: {exc}") from exc


__all__ = ["NativeTeamExecutor"]
