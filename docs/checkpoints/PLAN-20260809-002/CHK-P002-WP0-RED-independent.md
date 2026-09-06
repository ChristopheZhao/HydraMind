# CHK-P002-WP0-RED — independent main-agent verification

- Verified: 2026-09-05, native Windows, source baseline 463822168d8b92716725934f8082d893793dc86d.
- Worktree: D:/code/agent/framework/HydraMind-plan-20260809-002-truth
- Interpreter: D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe
- Source status: empty `git status --porcelain -- src`; no production implementation during WP0.
- Main-source/test status remains unchanged. No commit, push, live network or credentials used.

## Independent command results

1. Four test_plan002_* modules: **26 passed, 74 xfailed in 3.12s**; exit 0.
2. Same four modules with --runxfail: **74 failed, 26 passed in 3.12s**; expected exit 1.
   All 74 failures correspond to assertion-level contract violations; there are no collection
   errors, fixture errors or unexpected failures hidden as xfail. Default xfail is strict
   and permits AssertionError only.
3. Existing provider/protocol/planner/planning-quality/child-commit/durable-interaction tests
   plus static/goal execution binding, execution SoT RED regressions and S4 owner boundary:
   **99 passed in 2.45s**; exit 0.
4. Ruff check on the four new modules: All checks passed. Git diff --check: clean.

## Boundary review

- Provider malformed/empty/reasoning-only/finish cases really create successful episode
  proposals and committed success today. Inconsistent or truncated tool responses can
  also execute the configured probe tool. Tests count COMPLETE authorization, not legal
  authorization of a FAIL proposal.
- HTTP 200 invalid/non-object JSON reaches the default body decoder, then becomes retryable
  TRANSPORT today; tests require nonretryable RESPONSE, without calling a real endpoint.
- Aggregate fixtures use a persisted TeamSpec, admitted child executions and actual child
  GateResults. Forged first commit mutates full session; completed replay skips source
  revalidation. Existing first-commit message protection and conflict replay remain green.
- Real native team execution commits vote/coordinator outputs, survives SQLite reopen, and
  a fresh Orchestrator makes zero new Agent calls with the full session unchanged.
- Initial/revise syntax and semantic repair exceed cap=1, including retry+repair composition;
  False/unknown errors are retried. Cap 0/2, new operation, true retry and cancellation controls
  discriminate the intended failure from fixture behavior.
- Unsupported requirements survive admission via static file/direct Orchestrator/queued goal;
  goal revision commits unsupported acceptance/verifier obligations. Supported existence,
  containment and Agent rubric still produce real evidence and successful authorization.

## Durable and ownership conclusion

No new RuntimeSession field is justified. Persisted blueprint/team, child outcome/digest,
GateResult and full messages supply the needed aggregate source. Store deep copying/SQLite
serialization already isolate persisted nested data. Repair diagnostics are operation-local.
The repair is validation and accounting, never Control-produced Agent decisions or a second
ledger. Exact storage-only create/static revision and configured-stack restart cases remain
WP3 follow-through, not claimed as executed by the current matrix.

## Baseline test file SHA256

| File | SHA256 before production repairs |
|---|---|
| test_plan002_provider_truth.py | 7DF8C4D6608F22BF29887BD2C23FBD3DFDB0E1111700EE7ADC3409AD1BC66651 |
| test_plan002_outcome_truth.py | DD73BC5E7CDD7A402AA77C35A4B0B3D532DAFF038C528249FEE5F242DD158EB5 |
| test_plan002_planner_truth.py | EC1CF21B73791915B53ED1D2E4101C110815DC54CDB3D08EE764D0FE38ABC66E |
| test_plan002_proof_truth.py | 75002875AA3CA4690B8E2F8F56B5C3A2D3C9541DD008C3D439EC1A44A46C9C37 |

The independent full-suite pre-implementation baseline is separately recorded in
baseline-20260905.md: native Windows 1005/7, including historical audit and portability
failures. These are visible baseline failures, not silently waived or repaired here.

