"""Tracked S1 audit-core reproducibility tests."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import ModuleType


def _load_probe() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "check_s1_audit_core.py"
    spec = importlib.util.spec_from_file_location("check_s1_audit_core", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_tracked_s1_audit_core_is_internally_valid() -> None:
    root = Path(__file__).resolve().parents[2]
    assert _load_probe().check(root) == []


def test_probe_rejects_tampered_tracked_ledger(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    target = tmp_path / "repo"
    shutil.copytree(root / "docs" / "reviews", target / "docs" / "reviews")
    ledger = target / "docs" / "reviews" / "PLAN-20260718-002" / "findings.json"
    ledger.write_text(ledger.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    errors = _load_probe().check(target)
    assert any("digest mismatch" in error for error in errors)


def test_probe_rejects_tampered_execution_output(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    target = tmp_path / "repo"
    shutil.copytree(root / "docs" / "reviews", target / "docs" / "reviews")
    output = (
        target
        / "docs"
        / "reviews"
        / "PLAN-20260718-002"
        / "executions"
        / "s1-targeted.txt"
    )
    output.write_text("fabricated pass\n", encoding="utf-8")

    errors = _load_probe().check(target)
    assert any("s1-targeted.txt" in error and "digest mismatch" in error for error in errors)


def test_probe_rejects_non_acceptance_verdict(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    target = tmp_path / "repo"
    shutil.copytree(root / "docs" / "reviews", target / "docs" / "reviews")
    verdict = (
        target
        / "docs"
        / "reviews"
        / "PLAN-20260718-002"
        / "acceptance"
        / "CHK-S1-A-independent-review.json"
    )
    payload = verdict.read_text(encoding="utf-8").replace(
        '"code_verdict": "accept"',
        '"code_verdict": "revise"',
    )
    verdict.write_text(payload, encoding="utf-8")

    errors = _load_probe().check(target)
    assert "independent acceptance code verdict is not accept" in errors


def test_probe_rejects_pytest_count_classification_drift(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    target = tmp_path / "repo"
    shutil.copytree(root / "docs" / "reviews", target / "docs" / "reviews")
    manifest = (
        target
        / "docs"
        / "reviews"
        / "PLAN-20260718-002"
        / "evidence-manifest.json"
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    for execution in payload["executions"]:
        if execution["id"] == "full_pytest_windows":
            execution["classification"]["passed"] -= 1
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    errors = _load_probe().check(target)
    assert (
        "full Windows pytest classification must match raw failed/passed counts" in errors
    )
