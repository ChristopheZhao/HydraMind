"""Verification helper module boundary tests."""

from __future__ import annotations

from hydramind.control import (
    TaskContract,
    VerifierProofStatus,
)
from hydramind.control.verifier_contracts import VerificationContractProvenance
from hydramind.orchestration.verification_content import (
    check_local_assets,
    extract_image_targets,
)


def _provenance() -> VerificationContractProvenance:
    return VerificationContractProvenance(
        task_contract=TaskContract(),
        task_contract_ref="workflow://test/task-contract",
        task_contract_digest="sha256:" + "1" * 64,
        quality_contract_ref="workflow://test/quality-contract",
        quality_contract_digest="sha256:" + "2" * 64,
    )


def test_content_helpers_resolve_markdown_relative_assets(tmp_path) -> None:
    asset_path = tmp_path / "reports" / "assets" / "chart.png"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(b"png")
    text = "![chart](assets/chart.png) ![missing](assets/missing.png)"
    feedback = []

    result = check_local_assets(
        extract_image_targets(text),
        tmp_path,
        "reports/report.md",
        feedback,
        "write",
        _provenance(),
    )

    assert result.proof_status is VerifierProofStatus.FAILED
    assert result.artifact_evidence is not None
    assert result.artifact_evidence.present_refs == ("assets/chart.png",)
    assert result.artifact_evidence.missing_refs == ("assets/missing.png",)
    assert feedback[0].source == "verifier.content_quality"
