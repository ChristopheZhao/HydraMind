"""Example audio-delivery gate for the short_video reference workflow."""

from __future__ import annotations

from hydramind.control import (
    CheckCategory,
    CheckStatus,
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    NodeState,
    RuntimeSession,
)
from hydramind.gating import GateContract, GateEvaluator, GateRegistry


class AudioDeliveryGateEvaluator(GateEvaluator):
    """Reports one delivery fact: the audio node produced a delivery artifact."""

    name = "workflow_video_audio_delivery"
    contract = GateContract(
        ref="example.short-video.audio-delivery",
        version="1",
        description="The audio step must produce a delivery artifact or explanation.",
        applies_to_nodes=("audio",),
        category=CheckCategory.DELIVERY,
    )

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult:
        del session
        has_delivery = bool(outcome.report.output)
        return GateEvaluatorResult(
            evaluator_ref=self.name,
            contract_ref=self.contract.ref,
            contract_version=self.contract.version,
            contract_digest=self.contract.digest,
            category=CheckCategory.DELIVERY,
            status=CheckStatus.PASSED if has_delivery else CheckStatus.FAILED,
            evidence_refs=outcome.trace_event_refs,
            feedback=(
                ()
                if has_delivery
                else (
                    FeedbackRecord(
                        source=self.name,
                        message="audio delivery manifest is missing",
                        target_node_key=node.key,
                        severity="error",
                        evidence_refs=outcome.trace_event_refs,
                    ),
                )
            ),
            reason_code=(
                "artifact_present" if has_delivery else "audio_manifest_missing"
            ),
        )


def build_gate_registry() -> GateRegistry:
    return GateRegistry(
        [AudioDeliveryGateEvaluator()],
        profile_ref="example.short-video",
        profile_version="1",
    )
