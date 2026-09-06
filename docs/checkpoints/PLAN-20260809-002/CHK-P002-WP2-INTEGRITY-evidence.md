# CHK-P002-WP2-INTEGRITY — main independent evidence

- Date: 2026-09-05; isolated HEAD 463822168d8b92716725934f8082d893793dc86d.
- Contract: dev-notes/plans/PLAN-20260809-002-WP2-contract.md.
- Main read both complete executor artifacts and inspected production/test diffs.
- Executor outcome evidence: D:/code/agent/framework/HydraMind-plan-20260809-002-truth/docs/checkpoints/PLAN-20260809-002/CHK-P002-WP2-OUTCOME-evidence.md.
- Executor planner evidence: D:/code/agent/framework/HydraMind-plan-20260809-002-truth/docs/checkpoints/PLAN-20260809-002/CHK-P002-WP2-PLANNER-evidence.md.
- Provider supplement: CHK-P002-WP1-DECODE-review.md and updated provider gate.

## Closure

Control validates source rather than supplying Agent judgment. Full source checks precede
first commit and completed replay; typed caller equality alone is no longer authority.
The source-only helper reuses existing MAS canonicalization, not Orchestration business
helpers. Coordinator summary is exact committed output; all-invalid ballots may retain
an explicit no-winner fact, not a fabricated winner or new completion policy.
Missing options/ties fail closed without designing arbitration. Shared COLLECT/Debate
choreography is unchanged and is not claimed as adaptive correctness.

One existing Control module and one new pure helper implement this source boundary.
Planner changes are limited to cumulative budget / typed retry in planning_invocation.py
and two failure-status assignments in planning.py. No RuntimeSession fields were added.
Fixture revisions persist the actual admitted TeamSpec/options; pre-effect, replay and
Gate assertions are retained. The historical alpha-first success fixture now checks
accepted fail-closed behavior instead of being used as a correctness oracle.

## Independent validation

The root first reran planner+original planner tests: 79 passed in 1.20s. Provider rerun:
147 passed in 1.46s. Preliminary expanded run 548/31 preceded the final two stored-schema
negative cases; final frozen-source run is **550 passed, 31 xfailed in 13.05s**.
Only the frozen final run is used for this gate. The 31 RED are explicitly WP3.
Full Ruff passes and strict mypy reports 149 source files clean. Diff check passes.
Independent non-executor reviewer also inspected WP2 boundaries and ran 242 focused
cases (4.70s), finding no ownership issue; this is additional review evidence, not the
later formal whole-plan acceptance. Full-suite baseline comparison remains WP4.

Exact final commands (cwd D:/code/agent/framework/HydraMind-plan-20260809-002-truth, PYTHONPATH=src;.):

    D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m pytest tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_proof_truth.py tests/contract/test_openai_compatible_backend.py tests/contract/test_protocol_outcomes.py tests/orchestration/test_model_goal_planner.py tests/orchestration/test_planning_quality_contract.py tests/control/test_child_execution_commit.py tests/control/test_durable_interaction.py tests/runtime/test_static_execution_binding.py tests/runtime/test_goal_execution_binding.py tests/runtime/test_execution_sot_wp0_red.py tests/orchestration/test_s4_owner_boundary_red.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py tests/orchestration/test_execution_harness.py tests/orchestration/test_collaboration.py tests/orchestration/test_interaction_resume.py tests/control/test_child_execution_admission.py -q -r fE --tb=short -p no:cacheprovider

    D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m ruff check --no-cache src tests

    D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m mypy --cache-dir C:/Users/39845/AppData/Local/Temp/p002-main-wp2-final-mypy src/hydramind

    git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth -C D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check

Main src/tests remain zero diff. No stage, commit, push or PLAN-001 activation occurred.
