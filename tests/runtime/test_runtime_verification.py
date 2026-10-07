"""Runtime verifier stack assembly tests."""

from __future__ import annotations

import inspect

from hydramind.orchestration import (
    ArtifactContainmentVerifierRunner,
    CompositeVerifierRunner,
    TaskContractVerifierRunner,
)
from hydramind.runtime_verification import build_default_goal_verifier_runner


def test_default_goal_verifier_runner_is_deterministic_only(tmp_path) -> None:
    # ADR-0015 D7: no model judge in the stack, so assembly takes no provider.
    assert "provider" not in inspect.signature(build_default_goal_verifier_runner).parameters
    runner = build_default_goal_verifier_runner(artifact_root=tmp_path)

    assert isinstance(runner, CompositeVerifierRunner)
    assert [type(item) for item in runner.runners] == [
        TaskContractVerifierRunner,
        ArtifactContainmentVerifierRunner,
    ]
    assert all(
        type(item).__name__ != "ContentQualityVerifierRunner"
        for item in runner.runners
    )
