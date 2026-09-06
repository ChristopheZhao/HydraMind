# CHK-P002-TRUTH — acceptance checklist (passed 2026-09-05)

WP3 gate passed before WP4. Scope/standards were fixed before final runs. Main issued
pass after frozen-source checks, exact baseline comparison and independent accept review.

- [x] WP0 original RED and all expanded PLAN-002 cases are ordinary green.
- [x] WP1/WP2/WP3 gates close without Agent ownership or schema/platform expansion.
- [x] Full-suite original exit/result and exact seven baseline identities/causes are visible.
- [x] All non-baseline tests pass; no new expected failures, skips or removed requirements.
- [x] Historical audit returns the identical 12 baseline errors, not missing Git anchors.
- [x] Full Ruff/strict mypy/diff check pass; main src/tests and implementation index unchanged.
- [x] Independent formal review accepts contract closure and evidence sufficiency.

## Execution environment and baseline comparison

Cwd: D:/code/agent/framework/HydraMind-plan-20260809-002-truth.
Set PYTHONPATH=src;., PYTHONDONTWRITEBYTECODE=1, and per-process Git safe.directory to
that exact worktree (no global Git configuration changes). Verify hydramind.__file__.
Run the entire suite first with D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m pytest -q -r fE --tb=short -p no:cacheprovider.
Record its original exit code. Compare failures to baseline-20260905.md and the captured
baseline-repeat-20260905.txt (main 1005 passed / 7 failed, audit12, unchanged source).

The full run is required diagnostic comparison evidence, not a silently ignored failed
validation command. Any new test identity or different failure cause must be investigated.
The mandatory regression command below deselects only those same seven identities; this
is scoped regression acceptance, not a waiver or a claim that the full suite is green.
A separate read-only audit comparison must retain identical errors and untouched audit files.

The final gate consumes CHK-P002-TRUTH-evidence.json and the non-executor-produced
CHK-P002-TRUTH-acceptance-review.json. Executor summaries alone cannot authorize acceptance.
No commit, push, merge or PLAN-001 activation follows from this technical gate.

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260809-002",
  "checkpoint": "CHK-P002-TRUTH",
  "title": "Execution truth scoped acceptance",
  "profile": "acceptance",
  "acceptance_target": "Close five PLAN-002 execution-truth boundaries, no new failures versus the unchanged native Windows baseline; preserve S4/PLAN003 and Agent ownership.",
  "required_evidence": [
    "WP0 RED to ordinary green across all five boundaries and expanded negatives",
    "WP1/WP2/WP3 gates and exact frozen-worktree code/source review",
    "Full native Windows pytest output: exact seven baseline failures and unchanged causes, not a full-green claim",
    "All tests excluding only the exact seven baseline IDs pass, with no PLAN002 xfail/skip",
    "Unchanged12audit errors compared directly; no audit artifact repair",
    "Full src/tests Ruff, strict mypy, main src/tests zero diff, index/HEAD unchanged",
    "Formal evidence.json and independent reviewer accept artifact"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m pytest -q -r fE --tb=short -p no:cacheprovider --deselect tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid --deselect tests/test_cli_runtime.py::test_cli_goal_runs_approved_process_for_expected_artifact --deselect tests/test_cli_runtime.py::test_cli_worker_goal_once_runs_approved_process_for_expected_artifact --deselect tests/test_p0_acceptance_script.py::test_local_acceptance_uses_enqueued_session_id --deselect tests/test_p0_acceptance_script.py::test_full_acceptance_runs_live_steps_and_gate --deselect tests/test_p0_acceptance_script.py::test_full_acceptance_skips_live_steps_when_env_preflight_fails --deselect tests/tools/test_registry_and_runner.py::test_process_run_executes_allowlisted_command_under_artifact_root",
    "D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m ruff check --no-cache src tests",
    "D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m mypy --cache-dir C:/Users/39845/AppData/Local/Temp/p002-main-final-mypy src/hydramind",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth -C D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "SCOPE_CHANGE_REQUIRED",
    "AGENT_OWNER_CHANGE_REQUIRED",
    "NEW_DURABLE_FIELD_REQUIRED"
  ]
}
-->
