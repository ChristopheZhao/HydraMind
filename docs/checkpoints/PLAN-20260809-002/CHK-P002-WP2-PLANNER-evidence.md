# CHK-P002-WP2-PLANNER — executor evidence

- Date: 2026-09-05
- Plan: PLAN-20260809-002, WP2 planner repair/retry subtask
- Contract: main `dev-notes/plans/PLAN-20260809-002-WP2-contract.md`
- Worktree: `D:\code\agent\framework\HydraMind-plan-20260809-002-truth`
- Branch: `codex/plan-20260809-002-truth`
- HEAD: `463822168d8b92716725934f8082d893793dc86d`
- Executor evidence only; the parent owns the independent WP2 checkpoint verdict.

## Result and scope

The eight WP0 planner RED cases are now ordinary passing regressions. The final
planner truth module has **66 passed**, with no xfail markers. Expanded selected
regression has **311 passed**. Ruff passes on the four changed Python files; strict
mypy passes on both changed source files. `git diff --check` passes.

This executor changed only:

1. `src/hydramind/orchestration/planning_invocation.py`
2. `src/hydramind/orchestration/planning.py`
3. `tests/contract/test_plan002_planner_truth.py`
4. `tests/orchestration/test_model_goal_planner.py`
5. This evidence file.

The shared worktree also contains earlier WP0/WP1 changes and parallel Control
implementation. Those files were not edited by this executor. No main source,
plan lifecycle, memory, gate verdict, provider implementation, proof implementation,
or public API was changed here. No stage, commit, push, or live provider call ran.

## First failure and smallest repair

An independent pre-change run with `--runxfail` reproduced **8 failed, 14 passed**:
initial/revise cap=1 issued three calls and two repairs; false/unknown failures each
retried and succeeded; interleaved retry plus repair issued five calls against an
upper bound of four.

`PlannerJsonInvoker.repair_planner_json` now checks the existing operation-local
`repair_count` before incrementing and invoking the model. Both syntax and semantic
repair use this same entry and dictionary. Removing the separate syntax enablement
check makes this single guard the authority for all repairs. A denied repair has no
provider effect and records failed diagnostics.

`invoke_provider` retries only `ProviderInvocationError` whose existing typed
`failure.retryable` is true. Non-retryable typed failures and unknown exceptions
mark diagnostics failed and propagate the original exception. The ordinary
`except Exception` branch only records failure and re-raises; it contains no retry.
Cancellation remains outside these handlers and propagates unchanged.

The count for a logical repair is incremented once before entering that request's
transport retry loop. With repair cap R and retry cap I, at most 1+R logical requests
can start and each has at most 1+I provider attempts. Thus total attempts are bounded
by `(1 + R) * (1 + I)`. No counter is stored on the invoker or RuntimeSession, so a
new initial/revise operation receives its own diagnostics and budget.

`planning.py` changes are exactly two `status = failed` assignments at final
semantic-repair validation failure. They preserve truthful diagnostics without
changing planning, semantic defaults, payload projection, or repair strategy.
The existing one syntax repair / one semantic repair strategy is retained: a cap
of five permits but does not require additional attempts.

Two existing transient-timeout fixtures now raise typed TIMEOUT failures with
retryable=True. Raw `TimeoutError` is tested as an unknown exception that propagates
after one request. This corrects the fixtures to the declared provider contract.

## Executed planner matrix

Every row below runs both initial and revise operations. Diagnostic observation
wraps the real diagnostics factory and retains its actual dictionaries; no parser,
validator, provider invocation mechanism, or repair implementation is stubbed.

| Test name in `tests/contract/test_plan002_planner_truth.py` | Cases | Exact observed accounting |
|---|---:|---|
| `test_syntax_and_semantic_repairs_share_one_operation_cap` | 8 | Caps 0/1 stop with calls 1/2, repairs 0/1, retries 0. Caps 2/5 succeed with calls 3, repairs 2, retries 0. Terminal failures have failed diagnostics. |
| `test_new_operation_receives_its_own_budget` | 2 | Two successful operations each report calls 2, repairs 1; total provider calls 4. |
| `test_only_explicit_retryable_provider_failure_is_retried` | 12 | True: calls 2, retries 1. False, omitted retryability, RuntimeError, raw TimeoutError and cancellation: calls 1, retries 0. Original error identity is preserved. |
| `test_retryable_failure_stops_at_declared_limit` | 6 | Retry caps 0/1/2 yield calls 1/2/3, retries 0/1/2, repairs 0, failed status and the original typed error. |
| `test_transport_retry_does_not_regrant_logical_repair_budget` | 4 | Repair cap 1: calls 4, repairs 1, retries 2, failure. Cap 2: calls 5, repairs 2, retries 2, success. |
| `test_repair_requests_preserve_failure_retryability` | 24 | Both syntax and semantic repair. True: total calls 3, repairs 1, retries 1. Other five kinds: calls 2, repairs 1, retries 0, original error propagated. |
| `test_retryable_repair_failure_stops_at_its_request_limit` | 4 | Both repair phases exhaust retry cap 2 after total calls 4, repairs 1, retries 2, even with repair cap 5. |
| `test_each_logical_request_can_consume_its_retry_budget` | 2 | Repair cap 2 / retry cap 2: exactly 9 calls, repairs 2, retries 6. Each three-attempt logical request preserves the same prompt. |
| `test_failed_operation_does_not_consume_the_next_operations_budget` | 2 | Failed initial then successful revise, and reverse: separate dictionaries, each calls 2 / repairs 1 / retries 0; total calls 4. |
| `test_semantic_repair_failure_has_truthful_diagnostics` | 2 | Final semantic failure reports failed status, calls 2, repairs 1, retries 0 without exhausting cap 5. |
| Total | **66** | All ordinary green tests. |

Cancellation cases assert exception identity and no subsequent request; they do not
catch cancellation in production merely to publish a status. Failed-operation
diagnostics are observed in the test fixture, not added to a new durable schema or
new public exception payload.

## Exact verification commands and outputs

All commands ran with the implementation worktree as cwd in Windows PowerShell.
The import check printed the implementation worktree's `src\hydramind\__init__.py`.

```powershell
$env:PYTHONPATH='src;.'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -c "import hydramind; print(hydramind.__file__)"
```

Pre-change RED replay, exit 1, **8 failed / 14 passed in 0.82s**:

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_planner_truth.py --runxfail -p no:cacheprovider --tb=short
```

Expanded selected regression, exit 0, **311 passed in 5.47s**:

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_planner_truth.py tests/orchestration/test_model_goal_planner.py tests/orchestration/test_planning_quality_contract.py tests/contract/test_plan002_provider_truth.py tests/contract/test_openai_compatible_backend.py tests/runtime/test_goal_execution_binding.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py -p no:cacheprovider --tb=short
```

Final planner run after the final test-only lint correction, exit 0,
**66 passed in 0.92s**:

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_planner_truth.py -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m ruff check --no-cache src/hydramind/orchestration/planning.py src/hydramind/orchestration/planning_invocation.py tests/contract/test_plan002_planner_truth.py tests/orchestration/test_model_goal_planner.py
```

Ruff: **All checks passed**. Earlier local Ruff findings were one import group and
one regex requiring a raw string; both were corrected. The final correction does
not change the regex value or production behavior.

Strict mypy uses the repository's `strict = true` configuration and an isolated
temporary cache. Exit 0: **Success: no issues found in 2 source files**.

```powershell
$plannerCache = Join-Path ([System.IO.Path]::GetTempPath()) ('p002-wp2-planner-mypy-' + [guid]::NewGuid().ToString('N'))
Write-Output $plannerCache
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m mypy --cache-dir $plannerCache src/hydramind/orchestration/planning_invocation.py src/hydramind/orchestration/planning.py
```

The resolved cache was
`C:\Users\39845\AppData\Local\Temp\p002-wp2-planner-mypy-e36da08238354e8bb7aefd9ab4aed250`.

```powershell
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth rev-parse --abbrev-ref HEAD
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth rev-parse HEAD
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff -- src/hydramind/orchestration/planning_invocation.py src/hydramind/orchestration/planning.py tests/orchestration/test_model_goal_planner.py
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check
```

The tracked planner source diff is 9 additions / 6 removals in the invoker and
2 additions / 0 removals in planning.py. The WP0 planner test remains an untracked
addition in the shared worktree and was inspected directly and checked by Ruff.
Git reports normal LF/CRLF conversion notices; no whitespace errors were reported.

## Agentic boundary self-review and limits

Self-review verdict: root-cause resource/exception-boundary repair. The mechanism
executes configured budgets and the provider's explicit retryability. Agent-produced
plans, corrections and strategy remain owned by the Agent; the repair prompt stays
in builtin prompt configuration. The change does not infer domain meaning, grant
Gate authorization, mutate RuntimeSession, introduce durable fields or implement
a provider/planner FSM. PLAN-003 `max_auto_repairs` is untouched.

The listed matrix is deterministic and does not test live vendors, backoff timing,
or real network cancellation. It tests cancellation propagated by the provider at
initial and repair awaits. The current bounded repair strategy is not expanded to
use every permitted repair. Control outcome/proof capability and full-suite
acceptance remain separate WP2/WP3/main-side work. The parent-reported unchanged
Windows baseline is 1005 passed / 7 failures (S1 audit and six portability cases);
this executor did not modify those tests or claim a full-suite pass.

Next owner: parent independently reruns the final shared tree and consumes this
artifact with the Control evidence for CHK-P002-WP2-INTEGRITY.
