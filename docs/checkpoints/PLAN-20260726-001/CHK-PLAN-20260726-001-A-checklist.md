# CHK-PLAN-20260726-001-A — mainline agentic integration

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260726-001",
  "checkpoint": "CHK-PLAN-20260726-001-A",
  "title": "Mainline agentic integration",
  "profile": "acceptance",
  "acceptance_target": "Confirm that main exactly contains accepted S1-S4 and still has one Control-owned agentic MAS authority chain without S5 expansion.",
  "required_evidence": [
    "main/source SHA and tree identity",
    "WP2 focused, raw, comparable and static verification",
    "independent read-only agentic MAS review"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    ".venv-wp2/Scripts/python.exe -m pytest -q tests/control/test_child_execution_admission.py tests/control/test_child_execution_commit.py tests/orchestration/test_s4_owner_boundary_red.py tests/contract/test_architecture_invariants.py",
    ".venv-wp2/Scripts/ruff.exe check .",
    ".venv-wp2/Scripts/mypy.exe --strict src/hydramind",
    "git -c safe.directory=D:/code/agent/framework/HydraMind diff --check",
    "git -c safe.directory=D:/code/agent/framework/HydraMind diff --quiet fd73ba5a5963126da97b79b5cfb1b443c5dd2dc8 HEAD --"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "SCOPE_CHANGE_REQUIRED",
    "ARCHITECTURE_REMEDIATION_REQUIRED",
    "NEEDS_USER_CONFIRMATION"
  ]
}
-->

## Acceptance

- [x] C-01/C-02: source and fast-forward ancestry are exact.
- [x] C-03: integrated tracked tree is identical to `fd73ba5`.
- [x] C-04: child effect requires pre-effect Control admission.
- [x] C-05: child outcome requires `GateResult` and atomic Control commit.
- [x] C-06: provider/raw/Orchestration durable authority bypasses remain absent.
- [x] C-07: WP2 regression and static verification have no new failures.
- [x] C-08: independent review and checkpoint verdict recorded; owner close remains separate.

No auto-fix, remediation, waiver, Manifest, ledger, production edit, or S5 work is authorized.
