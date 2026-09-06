# CHK-P002-WP3-CAPABILITY — executor evidence

- Date: 2026-09-05
- Slice: PLAN-20260809-002 / WP3 proof capability honesty
- Contract: main `dev-notes/plans/PLAN-20260809-002-WP3-contract.md`
- Prerequisite: parent recorded CHK-P002-WP2-INTEGRITY pass; prepared WP4 contract read.
- Branch/base: `codex/plan-20260809-002-truth` / `463822168d8b92716725934f8082d893793dc86d`
- Worktree: `D:\code\agent\framework\HydraMind-plan-20260809-002-truth`
- Executor evidence only; parent owns the independent checkpoint verdict.

## Outcome

All original 31 proof RED cases are now ordinary green assertions. The expanded proof
module has **116 passed in 1.74s**. All four PLAN-002 truth modules have **429 passed in
8.83s**, with no xfail/skip markers. Native Windows full regression using the same
per-process Git safe.directory as the baseline has **1434 passed, 7 failed in 32.58s**.
The seven failure identities and causes match the pre-implementation baseline exactly;
the audit still reports exactly 12 manifest mismatches and no unavailable-anchor errors.
Full src/tests Ruff passes; strict mypy passes for all 149 source files; diff check passes.

There are zero new RuntimeSession fields, ledgers, registries, manifests, schedulers or
FSMs. No Agent quality judgment, planning semantics, Gate proof standard or MAS governance
was moved into Control. Production WP1/WP2 files remain frozen.

## Source and ownership matrix

WP3 production scope: eight existing files, 130 additions / 35 deletions.

| Source | Responsibility / retained boundary |
|---|---|
| `control/verifier_contracts.py` | Pure required_verifier_refs derivation shared by admission, gate policy derivation and Gate coverage. Separately derives currently implemented proof activated by this TaskContract. Rejects unsupported mandatory refs and enabled rubric check names that are blank/duplicate. No runner import, model call or semantic assessment. |
| `control/workflow_contract.py` | Invokes the pure capability check on the strictly parsed TaskContract at the existing shared workflow admission. Static/typed-goal create and revision remain Control-owned; actual obligations remain forbidden with NO_GATE_REQUIRED. |
| `gating/evaluators/verifier_feedback.py` | Replaces only the duplicated required-ref derivation with the shared function. Duplicate evidence, exact coverage, profile, contract provenance, semantic invocation, typed evidence and status checks are unchanged. |
| `orchestration/verification.py` | Adds proof_refs(contract) to the existing VerifierRunner seam. Built-ins report only their activated proof; Composite preserves multiplicity. A pure configured-execution check requires exact, nonduplicated coverage; None means no runner. It does not run verify or inspect artifact existence at admission. |
| `orchestration/agent.py` | Checks configured producer coverage at construction and against the persisted workflow when reading an execution/resume session, before task effects or resume decisions. Existing workflow/profile binding runs first at resume and remains intact. |
| `orchestration/goal_agent_factory.py` | Exposes the same pure proof validation for a candidate plan using this factory's actual runner. Initial/rebuilt agents still go through the existing Orchestrator constructor. |
| `orchestration/goal_session_state.py` | Optional pure precommit callback validates updated plan derived from the same authoritative read that supplies expected_base_digest. No second candidate/state or additional precheck read is introduced. Existing Control stale-base check remains authoritative. |
| `orchestration/goal_agent.py` | Supplies the factory validation callback to existing apply_plan_delta; cache invalidation occurs only after accepted commit. Existing persisted workflow/profile/digest-keyed agent reconstruction is unchanged. |

Public descriptions updated only in `docs/architecture/30-gating.md` section 4 and
`docs/architecture/40-orchestration.md` section 6. No MAS section, ADR or historical
checkpoint was rewritten.

## Admissible proof contracts

- expected_artifacts activates artifact.exists with TaskContractVerifierRunner.
- A declared artifact plus local_asset_refs_under_artifact_root activates
  artifact.local_assets_contained with ArtifactContainmentVerifierRunner.
- A declared artifact plus enabled, uniquely named rubric checks activates
  artifact.semantic.<name> with SemanticArtifactVerifierRunner; actual judgment remains Agent-owned.
- Explicit refs must be active for this contract and actual runner. Disabled rubrics,
  undeclared semantic checks, inactive artifact refs and internal summary/provenance refs
  do not establish positive proof.
- Numeric/content thresholds, TaskContract.acceptance_criteria and negative_cases have
  no producer and fail closed. No field is silently dropped or translated into a rubric.
- GoalSpec.constraints/success_criteria remain unmodified Agent planning input.
- Storage-only admission checks implemented proof contracts, not a fabricated runner.
  Configured-runner guarantees apply to the public Control/SessionService + Orchestrator
  static/goal/create/revision/resume paths tested here. They are not a claim about arbitrary
  bare Provider or ExplicitSubmitExecutionHarness calls; lower-level episode composition
  requires configuration already validated by the runtime owner and existing Control
  admission. Actual Gate proof checks still apply; this is not a new Harness capability
  platform or an assertion that bare Provider calls perform workflow admission.

## Executable proof matrix

All entries below are in `tests/contract/test_plan002_proof_truth.py`.

| Test | Cases | Result / evidence |
|---|---:|---|
| test_unsupported_obligation_rejected_before_task_effect | 27 | Nine unsupported contracts through real static file, direct Agent and queued goal APIs; zero task effects and no admitted session. |
| test_revision_rejects_unsupported_proof_without_session_mutation | 2 | Real model goal revision rejects acceptance criteria/unknown proof; complete stored session equality. |
| test_direct_api_without_runner_cannot_admit_obligation | 2 | Expected artifact/semantic obligations reject actual None runner before provider calls. |
| test_inert_quality_container_does_not_invent_a_proof_obligation | 2 | Empty/fully disabled quality container is preserved verbatim but does not invent a mandatory producer; real no-gate run completes. |
| test_supported_configured_producers_can_finish | 6 | Existence/containment/Agent rubric with implicit and explicit refs; real typed evidence, exact required coverage, task/quality digests, semantic invocation trace/model and authorizing GateResult. |
| test_unclosable_proof_shape_is_rejected_before_task_effect | 3 | Duplicate rubric names, blank rubric name, duplicate actual Composite producer reject before task calls. |
| test_storage_only_public_admission_rejects_unproducible_obligations | 56 | Four storage-only public entries × 14 unsupported/inactive/internal refs. Creates retain zero IDs; revisions retain whole session JSON/digest/version. |
| test_actual_runner_coverage_is_required_at_each_execution_entry | 10 | None/incomplete stack across direct, goal initial, goal revision, direct resume and fresh SQLite goal resume. Revision/resume rejection is zero mutation and zero task calls. |
| test_capability_declaration_is_not_gate_proof | 1 | A runner claiming exact capability but returning no evidence passes composition validation, executes verify once, then original Gate yields NOT_PROVEN with no COMPLETE authorization. |
| test_goal_constraints_and_success_criteria_remain_agent_inputs | 1 | Goal input is preserved and sent to planner; no implicit TaskContract criteria conversion. |
| test_explicit_required_gate_is_not_downgraded_for_inert_contract | 1 | Explicit REQUIRED remains REQUIRED; absent evidence still waits at Gate. |
| test_goal_revision_validates_exact_snapshot_candidate_and_retains_stale_base_guard | 2 | Recording real runner checks the exact submitted candidate; injected concurrent Control revision changes the base and original CAS rejects stale candidate without overwriting the concurrent session. |
| test_actual_obligations_remain_forbidden_on_no_gate_nodes | 3 | Artifact, containment and semantic obligations still reject NO_GATE_REQUIRED at storage admission. |

Total: 116 ordinary passing cases. Tests exercise real public entry points rather than
counting a helper exception or an invalid fixture setup as admission success.

## Additional RED and semantic refinement evidence

Before the local rejection was added, the three new unclosable-proof production tests
failed: duplicate/blank semantic names each executed two provider calls, duplicate
Composite producer executed one task call, and none was rejected at admission.
The final three cases reject before effects; Gate's duplicate evidence check was not changed.

The two inert-quality controls were also run against unchanged main source using
PYTHONPATH=`D:\code\agent\framework\HydraMind\src;.`. Both failed with actual session
status waiting_gate, because container presence alone selected REQUIRED despite zero
active proof refs. With shared required-ref derivation they complete and preserve the
entire original quality container. Default containment=True still creates a real obligation;
disabled rubric plus explicit semantic refs still rejects; explicit REQUIRED is not changed.

Shared workflow admission is also reached by ModelGoalPlanner's existing semantic-repair
loop. The queued-goal original WP0 fixture therefore now supplies two identical unsupported
proposals and asserts exactly two planner calls, no task calls and no session admission.
It does not rely on MockProvider's default subsequent output to erase a mandatory requirement.
The revision fixture explicitly selects max_json_repairs=0 and retains exactly two total
planner calls (initial and revision). Production planner/retry code was not changed.

## Necessary legacy fixture corrections

- `tests/orchestration/test_agent.py`: unknown execution mode may reject at constructor,
  earlier than start_session; the same error and empty store assertion remain.
- `tests/orchestration/test_goal_session_state.py` and
  `tests/orchestration/test_planning_quality_contract.py`: lossless quality projection/
  restart tests now explicitly declare a supported Agent rubric instead of unsupported
  numeric rules. Their round-trip/target-preservation assertions remain unchanged.
- `tests/orchestration/test_model_goal_planner.py`: its successful JSON-plan fixture uses
  an explicit research artifact instead of an unsupported mandatory acceptance criterion.
  The separate proof negative matrix still verifies criteria rejection.
- `tests/runtime/test_worker_host.py`: the former permanent post-task coverage-mismatch
  fixture now verifies pre-enqueue rejection, no session/artifact/task effect, and unchanged
  numeric requirements. It is not converted into a silent success.
- `tests/test_cli_runtime.py`: the positive quality persistence example now explicitly
  supplies a supported semantic rubric and verifies the same rubric survives goal/task
  persistence. No runtime conversion rule was added.

Parent additionally authorized a WP2 regression fixture follow-up in that last CLI file:
AutoModelPlannerProvider's transient timeout now uses existing ProviderInvocationError
with TIMEOUT/retryable=True. Successful retry retains exact planner/planner/writer calls;
exhaustion expects that typed error and exactly two planner calls with no worker. This
matches WP2's accepted root contract and changes no production provider/planner behavior.

## Validation commands

PowerShell cwd is the existing isolated worktree, using Python 3.12.1 from main .venv.
No live providers, credentials or network calls were used.

```powershell
$env:PYTHONPATH='src;.'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest tests/contract/test_plan002_proof_truth.py -q -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_proof_truth.py -q -p no:cacheprovider --tb=short
$env:GIT_CONFIG_COUNT='1'
$env:GIT_CONFIG_KEY_0='safe.directory'
$env:GIT_CONFIG_VALUE_0='D:/code/agent/framework/HydraMind-plan-20260809-002-truth'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m ruff check --no-cache src tests
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m mypy --cache-dir 'C:\Users\39845\AppData\Local\Temp\p002-wp3-mypy' src/hydramind
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --cached --stat
```

Results: proof 116 passed (1.74s); combined truth 429 passed (8.83s); full suite 1434
passed / 7 baseline failures (32.58s); Ruff clean; mypy 149 files clean; diff check clean;
index empty. All src/tests were frozen after these validations. Full run includes S4,
PLAN-003 binding/restart, recursive child/lease/atomic commit and verifier/Gate regression.

A second identical full command on the frozen source/test snapshot retained raw output:
**1434 passed, 7 failed in 44.41s**. The complete stdout/stderr is archived beside this
evidence as `CHK-P002-WP3-full-raw.txt`; all seven failure IDs and the 12 audit mismatches
are identical. The capture used `2>&1 | Tee-Object` and propagated `$LASTEXITCODE=1`;
no source/test change occurred between the two full runs.

The exact remaining full-suite failures are:

1. tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid
   — unchanged 12 historical manifest mismatches, no missing Git anchors.
2. tests/test_cli_runtime.py::test_cli_goal_runs_approved_process_for_expected_artifact
   — existing Windows argv backslash loss.
3. tests/test_cli_runtime.py::test_cli_worker_goal_once_runs_approved_process_for_expected_artifact
   — same argv portability issue.
4. tests/test_p0_acceptance_script.py::test_local_acceptance_uses_enqueued_session_id
5. tests/test_p0_acceptance_script.py::test_full_acceptance_runs_live_steps_and_gate
6. tests/test_p0_acceptance_script.py::test_full_acceptance_skips_live_steps_when_env_preflight_fails
   — all three execute a fake .py directly and fail WinError 193 on Windows.
7. tests/tools/test_registry_and_runner.py::test_process_run_executes_allowlisted_command_under_artifact_root
   — existing stdout CRLF versus LF assertion.

Compared to main `docs/checkpoints/PLAN-20260809-002/baseline-20260905.md` (1005/7),
no new failure identity or cause remains. The baseline is not waived and full suite is
not claimed green. An earlier discovery run lacked per-process safe.directory and
showed three extra audit anchor messages; the final same-environment run removes that
invocation artifact and compares the actual 12-mismatch baseline.

## Handoff

Source/tests/docs are frozen for independent parent review. No WP4 acceptance, owner final
acceptance, PLAN-001 activation or lifecycle mutation is claimed here. The prepared
WP4 acceptance contract remains gated on the parent's CHK-P002-WP3-CAPABILITY verdict.

No main files, Git index, commit, push, new worktree, permission configuration, durable
schema, Debate or general scheduling/platform implementation was changed by this task.
