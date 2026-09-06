# CHK-P002-WP3-CAPABILITY — main independent verification

Date: 2026-09-05. Frozen implementation worktree: D:/code/agent/framework/HydraMind-plan-20260809-002-truth,
branch codex/plan-20260809-002-truth, HEAD463822168d8b92716725934f8082d893793dc86d.
Main source/tests remain unchanged. No staging/commit/push/merge.

## Evidence inspected

Full executor artifact read:
D:/code/agent/framework/HydraMind-plan-20260809-002-truth/docs/checkpoints/PLAN-20260809-002/CHK-P002-WP3-CAPABILITY-evidence.md.
Main read the8 production diffs, proof matrix, revision CAS tests, changed legacy fixtures
and2 documentation sections. Independent architecture reviewer pre-review found no
ownership defect and required the capability-not-proof and bare-Harness boundaries;
both are now explicitly documented and the former has a production-path negative.
Formal whole-plan acceptance remains WP4, not satisfied by that pre-review.

## Root results

PYTHONPATH=src;. and PYTHONDONTWRITEBYTECODE=1, using main .venv-wp2 Python3.12.1.
Proof module:116 passed in1.83s. Expanded command:

```text
python -m pytest tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_proof_truth.py tests/runtime/test_static_execution_binding.py tests/runtime/test_goal_execution_binding.py tests/runtime/test_execution_sot_wp0_red.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py tests/orchestration/test_execution_harness.py tests/control/test_child_execution_admission.py -q -r fE --tb=short -p no:cacheprovider
```

553 passed in15.07s, exit0. Full src/tests Ruff passes. Strict mypy passes149 source
files. git diff --check exit0. rg found no xfail/skip markers in the four new truth modules.
Executor full-suite1434/7 is recorded but does not substitute root WP4 baseline comparison.

## Scope conclusions

Pure required refs are shared by admission and Gate; actual runner declarations are
checked at configured runtime entry, while Gate still requires exact real evidence,
provenance/profile/digests/duplicates/typed statuses. Blank/duplicate identities reject
before effects. Empty disabled quality is not itself an obligation, but default enabled
containment, explicit refs and explicit REQUIRED remain strict. Goal constraints remain
Agent input, not implicitly transformed TaskContracts. Revision validates the same
candidate/base snapshot and retains Control CAS rejection under a concurrent revision.

This pre-effect composition guarantee is for public static/goal orchestration paths,
not arbitrary naked Provider/Harness invocations. Low-level composition remains an
already-validated runtime precondition; recursive child execution preserves existing
admission and Gate boundaries. No new durable field, runner registry or second SoT.
WP2 CLI timeout fixture correction now reflects typed retryability and exact failure
call counts; no new production planner semantics. Historical governance/MAS docs and
seven Windows/audit baseline failures remain untouched.

Verdict: pass; enables only prepared WP4 acceptance under existing authority.

