"""Runtime-edge assembly for the default verifier stack."""

from __future__ import annotations

from pathlib import Path

from hydramind.orchestration import (
    ArtifactContainmentVerifierRunner,
    CompositeVerifierRunner,
    TaskContractVerifierRunner,
    VerifierRunner,
)


def build_default_goal_verifier_runner(*, artifact_root: Path) -> VerifierRunner:
    """Assemble the deterministic goal/workflow verifier stack (ADR-0015 D7).

    Review by a model is an MAS role, never gate evidence.
    """

    return CompositeVerifierRunner(
        runners=(
            TaskContractVerifierRunner(artifact_root),
            ArtifactContainmentVerifierRunner(artifact_root),
        )
    )
