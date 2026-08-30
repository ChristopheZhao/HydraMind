# CHK-P003-WP1-STATIC — Admitted static execution binding

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260809-003",
  "checkpoint": "CHK-P003-WP1-STATIC",
  "title": "WP1 admitted static execution binding",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && PYTHONPATH=src /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest -q tests/control/test_execution_profile.py tests/orchestration/test_prompts.py tests/runtime/test_static_execution_binding.py tests/runtime/test_execution_sot_wp0_red.py\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && PYTHONPATH=src /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest -q --runxfail tests/runtime/test_execution_sot_wp0_red.py::test_r01_static_resume_cannot_execute_current_workflow_b tests/runtime/test_execution_sot_wp0_red.py::test_r02_static_resume_cannot_execute_changed_external_prompt tests/runtime/test_execution_sot_wp0_red.py::test_r06_cross_runtime_resume_preserves_prior_facts_and_semantics tests/runtime/test_execution_sot_wp0_red.py::test_r07_static_corrupt_digest_rejects_without_durable_pollution\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && PYTHONPATH=src /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest -q tests/control/test_session_service.py tests/control/test_sqlite_session_store.py tests/control/test_execution_profile.py tests/orchestration/test_agent.py tests/orchestration/test_prompts.py tests/runtime/test_worker_host.py tests/runtime/test_queue_idempotency.py tests/runtime/test_static_execution_binding.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && PYTHONPATH=src /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m ruff check src/hydramind/control/__init__.py src/hydramind/control/models.py src/hydramind/control/session_lifecycle.py src/hydramind/control/session_service.py src/hydramind/orchestration/__init__.py src/hydramind/orchestration/agent.py src/hydramind/orchestration/prompts.py src/hydramind/runtime_bundle.py tests/control/test_execution_profile.py tests/contract/test_public_api_snapshot.py tests/orchestration/test_prompts.py tests/runtime/test_static_execution_binding.py tests/runtime/test_execution_sot_wp0_red.py\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && PYTHONPATH=src /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m mypy --strict src/hydramind/control/models.py src/hydramind/control/session_lifecycle.py src/hydramind/control/session_service.py src/hydramind/orchestration/__init__.py src/hydramind/orchestration/agent.py src/hydramind/orchestration/prompts.py src/hydramind/runtime_bundle.py src/hydramind/runtime_queue.py\"",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-003-wp0 diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Scope

This default-profile checkpoint closes PLAN-003 WP1 only. It verifies the one-field
effective-execution-profile substrate and static binding repair for R-01, R-02,
R-06 direct gate resume, and static R-07. It also verifies that R-03 through R-05
remain executable RED for WP2.

A passing verdict permits only PLAN-003 WP2 repair of R-03 through R-05 using the
existing profile field. It does not authorize a new RuntimeSession field, a second
SoT, PLAN-002, PLAN-001, Debate, commit, or push.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| Single durable binding field | PASS | `RuntimeSession.effective_execution_profile` is the only new field; typed model, RuntimeSession JSON, and SQLite round trips preserve it. `canonical_identity` is derived and not persisted. |
| R-01 workflow mismatch | PASS | Public queue path returns typed error/NACK_RETRY before attempt, lease, model, tool, gate, interaction, or transition effects. |
| R-02 prompt mismatch | PASS | Canonical empty/populated prompt identities detect content changes while ignoring mapping order; prompt B never executes for admitted A. |
| R-06 direct static resume | PASS | The shared Orchestrator validator runs before `Control.apply_decision`; the complete RuntimeSession and durable fingerprint remain unchanged. |
| Static R-07 corrupt blueprint/digest | PASS | Public worker rejects before effect and does not ACK the message. |
| R-03 through R-05 isolation | PASS as retained RED | Default run records exactly three audited XFAILs; `--runxfail` exposes exactly three ordinary failures and six passes. |
| Goal R-07 and queue R-08 guards | PASS | Existing goal corruption guard and identity-only queue semantics remain green. |
| Owner/layer boundaries | PASS | Control remains sole RuntimeSession writer; Orchestrator only exact-matches admitted/current execution facts; ExecutionHarness, GateResult, and atomic commit are unchanged. |
| Queue boundary | PASS | `runtime_queue` has no binding wrapper, concrete `SessionService` dependency, semantic payload, or duplicated validator. |
| Public API and impact regression | PASS | Export snapshot is synchronized; focused impact run passes 217 tests. |
| Forbidden expansion | PASS | No goal binding/cache repair, second durable state, registry, manifest, provider FSM, scheduler, PLAN-001/002, Debate, commit, or push. |

## Validation evidence

- Focused default: `19 passed, 3 xfailed in 13.73s`, exit 0.
- Explicit scope-isolation RED: `3 failed, 6 passed in 11.15s`, exit 1 as
  expected; the only failures are R-03, R-04, and R-05. This is negative-case
  evidence, not a passing-command substitution.
- WP1 target nodeids with `--runxfail`: `4 passed in 6.92s`, exit 0.
- Control/orchestration/queue/contract impact set: `217 passed in 29.09s`, exit 0.
- Public API snapshot independently: `1 passed in 6.27s`, exit 0.
- Ruff: `All checks passed!`.
- Strict mypy: `Success: no issues found in 8 source files`.
- `git diff --check`: exit 0.
- Embedded checklist spec and gate JSON required-field/schema compatibility:
  `PASS`.
- Bundled `checkpoint-gatekeeper` smoke: `passed`.
- Detailed evidence:
  `docs/checkpoints/PLAN-20260809-003/CHK-P003-WP1-STATIC-evidence.md`.

## Full-suite diagnostic baseline

The main agent ran the full suite: `1008 passed, 3 xfailed, 1 failed in 66.83s`.
The sole failure was `test_tracked_s1_audit_core_is_internally_valid`. WSL first
reported 15 unavailable anchors because it cannot resolve the Windows worktree
gitdir pointer. With the main Git directory, the result became 12 historical
manifest-digest mismatches; the same node in the unchanged main repository
reported the identical 12 mismatches.

This diagnostic is explicitly recorded as a pre-existing Windows checkout/
historical audit baseline. It is not silently waived, the gate standard is not
changed, and neither the S1 audit test nor its tracked data is modified.

## Durable and next-scope boundary

WP2 may populate the already-added `effective_execution_profile` with the
RED-proven resolved goal values and make goal worker/cache reconstruction consume
that admitted view. WP2 may add zero new RuntimeSession fields. It may not create
an independent profile digest ledger, second SoT, registry, manifest, migration
service, routing DSL, scheduler, provider FSM, or queue semantic payload.

Final checkpoint verdict: `pass`.
