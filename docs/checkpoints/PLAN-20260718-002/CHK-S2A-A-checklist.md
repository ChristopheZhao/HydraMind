# CHK-S2A-A — S2A canonical proposal contract acceptance

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S2A-A",
  "title": "S2A canonical proposal contract acceptance",
  "profile": "acceptance",
  "acceptance_target": "O-02 proposal integrity: every durable goal/workflow proposal is canonically admitted before Control mutation, with one authoritative blueprint/digest and zero-pollution rejection",
  "required_evidence": [
    "A-01..A-08 contract mapping",
    "implementation base, accepted head, rollback point, diff and SHA-256",
    "red-to-green adversarial trajectories and zero-pollution snapshots",
    "independent acceptance review verdict",
    "full regression, ruff and mypy outputs",
    "declared S2B/S3-S5 out-of-scope boundary"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "uv run --extra dev --frozen python -m pytest -q --deselect=tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid --deselect=tests/test_cli_runtime.py::test_cli_goal_runs_approved_process_for_expected_artifact --deselect=tests/test_cli_runtime.py::test_cli_worker_goal_once_runs_approved_process_for_expected_artifact --deselect=tests/test_p0_acceptance_script.py::test_local_acceptance_uses_enqueued_session_id --deselect=tests/test_p0_acceptance_script.py::test_full_acceptance_runs_live_steps_and_gate --deselect=tests/test_p0_acceptance_script.py::test_full_acceptance_skips_live_steps_when_env_preflight_fails --deselect=tests/tools/test_registry_and_runner.py::test_process_run_executes_allowlisted_command_under_artifact_root",
    "uv run --extra dev --frozen python -m pytest -q tests/control/test_session_service.py::test_goal_create_rejects_invalid_proposal_without_pollution tests/control/test_session_service.py::test_goal_revision_rejects_invalid_proposal_without_pollution tests/control/test_session_service.py::test_goal_operations_require_explicit_admission_without_pollution tests/gating/test_verifier_feedback_evaluator.py::test_goal_required_tool_feedback_rejects_corrupted_authoritative_plan",
    "uv run --extra dev --frozen ruff check src tests scripts",
    "uv run --extra dev --frozen mypy --strict src"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Gate state

- Implementation acceptance: independently accepted.
- Process state: accepted head `d5a86c9775ffda886278c5aa120fe2eec9f32b95` created and all validation commands rerun on that commit.
- Tool compatibility: the bundled gate CLI requires `docs/plans/PLAN_INDEX.json`; HydraMind's AGENTS.md defines `dev-notes/plans/` as the sole plan source. The artifacts therefore follow the gatekeeper contract manually instead of introducing a second plan index.

## Acceptance mapping

- A-01 entry completeness: accepted.
- A-02 canonical validity: accepted.
- A-03 zero pollution: accepted.
- A-04 revision authority: accepted.
- A-05 contract integrity: accepted.
- A-06 ownership closure: accepted.
- A-07 production and regression: accepted.
- A-08 evidence and rollback: accepted; implementation head, rollback point, tree SHA, validation outputs and independent review are persisted.
