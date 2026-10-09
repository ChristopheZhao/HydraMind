"""Validate the tracked PLAN-20260718-002 S1 audit core."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REQUIRED_IDS = {
    "HM-F1",
    "HM-F2",
    "HM-F3",
    "HM-F4",
    "HM-F5",
    "HM-F15",
    *(f"HM-20260717-{index:02d}" for index in range(1, 10)),
}
REQUIRED_FINDING_FIELDS = {
    "id",
    "title",
    "status",
    "severity",
    "owner_layer",
    "scope_limit",
    "evidence_summary",
    "code_anchors",
    "evidence_refs",
    "regression_owner",
}
REQUIRED_EXECUTION_IDS = {
    "s1_targeted",
    "ruff",
    "mypy",
    "audit_probe",
    "full_pytest_windows",
    "baseline_six_windows",
}
EXPECTED_EXIT_CODES = {
    "s1_targeted": 0,
    "ruff": 0,
    "mypy": 0,
    "audit_probe": 0,
    "full_pytest_windows": 1,
    "baseline_six_windows": 1,
}
EVIDENCE_EXECUTION_IDS = {
    "s1_targeted",
    "ruff",
    "audit_probe",
    "full_pytest_windows",
}
PRODUCT_EXECUTION_IDS = {"mypy"}
PYTEST_SUMMARY = re.compile(r"(?P<failed>\d+) failed, (?P<passed>\d+) passed")


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected JSON object")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _failed_node_ids(path: Path) -> set[str]:
    return {
        line.removeprefix("FAILED ").strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("FAILED ")
    }


def _pytest_counts(path: Path) -> tuple[int, int] | None:
    matches = list(PYTEST_SUMMARY.finditer(path.read_text(encoding="utf-8")))
    if not matches:
        return None
    final = matches[-1]
    return int(final.group("failed")), int(final.group("passed"))


def _anchored_file_exists(root: Path, anchor: Any, relative: str) -> bool:
    """A finding anchor deleted after the audit still exists at its Git anchor."""

    if not isinstance(anchor, str):
        return False
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{anchor}:{relative}"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def check(root: Path) -> list[str]:
    errors: list[str] = []
    audit_root = root / "docs" / "reviews" / "PLAN-20260718-002"
    ledger_path = audit_root / "findings.json"
    manifest_path = audit_root / "evidence-manifest.json"
    try:
        ledger = _load_json(ledger_path)
        manifest = _load_json(manifest_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return [str(exc)]

    findings = ledger.get("findings")
    if not isinstance(findings, list):
        errors.append("findings.json: findings must be a list")
        findings = []
    ids: list[str] = []
    for index, item in enumerate(findings):
        if not isinstance(item, dict):
            errors.append(f"findings[{index}] must be an object")
            continue
        missing = REQUIRED_FINDING_FIELDS - set(item)
        if missing:
            errors.append(f"findings[{index}] missing fields: {sorted(missing)}")
        evidence_refs = item.get("evidence_refs")
        if not isinstance(evidence_refs, list) or not evidence_refs or not all(
            isinstance(ref, str) and ref for ref in evidence_refs
        ):
            errors.append(f"findings[{index}] evidence_refs must be non-empty strings")
        code_anchors = item.get("code_anchors")
        if not isinstance(code_anchors, list) or not code_anchors or not all(
            isinstance(anchor, str) and anchor for anchor in code_anchors
        ):
            errors.append(f"findings[{index}] code_anchors must be non-empty strings")
        else:
            for relative in code_anchors:
                path = Path(relative)
                if path.is_absolute() or ".." in path.parts:
                    errors.append(
                        f"findings[{index}] code anchor must stay inside repo: {relative}"
                    )
                elif not (root / path).is_file() and not _anchored_file_exists(
                    root, ledger.get("finding_anchor"), relative
                ):
                    errors.append(
                        f"findings[{index}] code anchor is missing: {relative}"
                    )
        finding_id = item.get("id")
        if isinstance(finding_id, str):
            ids.append(finding_id)
    if set(ids) != REQUIRED_IDS:
        errors.append(
            "finding ID set mismatch: "
            f"missing={sorted(REQUIRED_IDS - set(ids))}, "
            f"extra={sorted(set(ids) - REQUIRED_IDS)}"
        )
    if len(ids) != len(set(ids)):
        errors.append("finding IDs must be unique")

    anchor = manifest.get("finding_anchor")
    if anchor != ledger.get("finding_anchor"):
        errors.append("manifest and ledger finding anchors differ")
    if isinstance(anchor, str):
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{anchor}^{{commit}}"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            errors.append(f"finding Git anchor is unavailable: {anchor}")
    implementation_commit = manifest.get("implementation_commit")
    if not isinstance(implementation_commit, str):
        errors.append("manifest implementation_commit must be a string")
    else:
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{implementation_commit}^{{commit}}"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            errors.append(
                f"implementation Git commit is unavailable: {implementation_commit}"
            )
    evidence_commit = manifest.get("evidence_commit")
    if not isinstance(evidence_commit, str):
        errors.append("manifest evidence_commit must be a string")
    else:
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{evidence_commit}^{{commit}}"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            errors.append(f"evidence Git commit is unavailable: {evidence_commit}")

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list):
        errors.append("manifest artifacts must be a list")
        artifacts = []
    artifact_hashes: dict[str, str] = {}
    for item in artifacts:
        if not isinstance(item, dict):
            errors.append("manifest artifact must be an object")
            continue
        relative = item.get("path")
        expected = item.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected, str):
            errors.append("manifest artifact path/sha256 must be strings")
            continue
        path = root / relative
        if not path.is_file():
            errors.append(f"manifest artifact missing: {relative}")
            continue
        actual = _sha256(path)
        if actual != expected:
            errors.append(
                f"manifest digest mismatch: {relative} expected={expected} actual={actual}"
            )
        artifact_hashes[relative] = expected

    executions = manifest.get("executions")
    if not isinstance(executions, list):
        errors.append("manifest executions must be a list")
        executions = []
    execution_ids: list[str] = []
    execution_by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(executions):
        if not isinstance(item, dict):
            errors.append(f"executions[{index}] must be an object")
            continue
        execution_id = item.get("id")
        if isinstance(execution_id, str):
            execution_ids.append(execution_id)
            execution_by_id[execution_id] = item
        for field in (
            "command",
            "expected_exit_code",
            "actual_exit_code",
            "git_sha",
            "captured_at",
            "runner_versions",
            "raw_output",
        ):
            if field not in item:
                errors.append(f"executions[{index}] missing field: {field}")
        expected_code = EXPECTED_EXIT_CODES.get(str(execution_id))
        if item.get("expected_exit_code") != expected_code:
            errors.append(
                f"executions[{index}] expected exit code must be {expected_code}"
            )
        if item.get("actual_exit_code") != expected_code:
            errors.append(f"executions[{index}] exit code did not match expectation")
        if execution_id == "baseline_six_windows":
            expected_sha = anchor
        elif execution_id in PRODUCT_EXECUTION_IDS:
            expected_sha = implementation_commit
        elif execution_id in EVIDENCE_EXECUTION_IDS:
            expected_sha = evidence_commit
        else:
            expected_sha = None
        if item.get("git_sha") != expected_sha:
            errors.append(f"executions[{index}] Git SHA does not match tested source")
        if not isinstance(item.get("command"), str) or not item.get("command"):
            errors.append(f"executions[{index}] command must be non-empty")
        if not isinstance(item.get("captured_at"), str) or not item.get("captured_at"):
            errors.append(f"executions[{index}] captured_at must be non-empty")
        versions = item.get("runner_versions")
        if not isinstance(versions, dict) or not versions:
            errors.append(f"executions[{index}] runner_versions must be non-empty")
        raw_output = item.get("raw_output")
        if not isinstance(raw_output, dict):
            errors.append(f"executions[{index}] raw_output must be an object")
            continue
        raw_path = raw_output.get("path")
        raw_hash = raw_output.get("sha256")
        if not isinstance(raw_path, str) or not isinstance(raw_hash, str):
            errors.append(f"executions[{index}] raw output path/hash must be strings")
        elif artifact_hashes.get(raw_path) != raw_hash:
            errors.append(
                f"executions[{index}] raw output is not hash-bound in artifacts: "
                f"{raw_path}"
            )
    if set(execution_ids) != REQUIRED_EXECUTION_IDS:
        errors.append(
            "execution ID set mismatch: "
            f"missing={sorted(REQUIRED_EXECUTION_IDS - set(execution_ids))}, "
            f"extra={sorted(set(execution_ids) - REQUIRED_EXECUTION_IDS)}"
        )
    if len(execution_ids) != len(set(execution_ids)):
        errors.append("execution IDs must be unique")

    current = execution_by_id.get("full_pytest_windows", {}).get("raw_output", {})
    baseline = execution_by_id.get("baseline_six_windows", {}).get("raw_output", {})
    current_path = current.get("path") if isinstance(current, dict) else None
    baseline_path = baseline.get("path") if isinstance(baseline, dict) else None
    if isinstance(current_path, str) and isinstance(baseline_path, str):
        current_failures = _failed_node_ids(root / current_path)
        baseline_failures = _failed_node_ids(root / baseline_path)
        if len(current_failures) != 6 or current_failures != baseline_failures:
            errors.append(
                "Windows current/base failure node-ID sets must match exactly at six"
            )
        counts = _pytest_counts(root / current_path)
        if counts is None or counts[0] != 6 or counts[1] <= 0:
            errors.append(
                "full Windows pytest summary must report exactly six failures and passes"
            )
        classification = execution_by_id.get("full_pytest_windows", {}).get(
            "classification"
        )
        if not isinstance(classification, dict) or (
            classification.get("failed"), classification.get("passed")
        ) != counts:
            errors.append(
                "full Windows pytest classification must match raw failed/passed counts"
            )
        baseline_command = execution_by_id.get("baseline_six_windows", {}).get(
            "command"
        )
        if not isinstance(baseline_command, str) or any(
            marker in baseline_command for marker in ("<", ">")
        ):
            errors.append("baseline Windows command must be exact and placeholder-free")
        elif any(node_id not in baseline_command for node_id in baseline_failures):
            errors.append("baseline Windows command must include all six node IDs")

    acceptance = manifest.get("acceptance")
    if not isinstance(acceptance, dict):
        errors.append("manifest acceptance must be an object")
    else:
        acceptance_path = acceptance.get("path")
        acceptance_hash = acceptance.get("sha256")
        if not isinstance(acceptance_path, str) or not isinstance(
            acceptance_hash, str
        ):
            errors.append("acceptance path/sha256 must be strings")
        elif artifact_hashes.get(acceptance_path) != acceptance_hash:
            errors.append("acceptance artifact is not hash-bound in artifacts")
        else:
            try:
                verdict = _load_json(root / acceptance_path)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                errors.append(str(exc))
            else:
                if verdict.get("code_verdict") != "accept":
                    errors.append("independent acceptance code verdict is not accept")
                if verdict.get("code_blockers") != []:
                    errors.append("independent acceptance still has code blockers")
    return errors


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    errors = check(root)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print(
        "OK: PLAN-20260718-002 S1 audit core; "
        f"findings={len(REQUIRED_IDS)}; anchor=b59831436d01"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
