"""Example audio-delivery gate for the short_video reference workflow."""

from __future__ import annotations

from hydramind.control import (
    ExecutionEpisodeOutcome,
    FeedbackRecord,
    GateEvaluatorResult,
    GateVerdict,
    NodeState,
    RuntimeSession,
)
from hydramind.gating import GateContract, GateEvaluator, GateRegistry, GateSeverity


class AudioDeliveryGateEvaluator(GateEvaluator):
    """Checks that the audio node produced at least one delivery artifact."""

    name = "workflow_video_audio_delivery"
    contract = GateContract(
        ref="example.short-video.audio-delivery",
        version="1",
        description="The audio step must produce a delivery artifact or explanation.",
        applies_to_nodes=("audio",),
        severity=GateSeverity.ADVISORY,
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
            verdict=(
                GateVerdict.PASS
                if has_delivery
                else GateVerdict.REQUIRES_DECISION
            ),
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
