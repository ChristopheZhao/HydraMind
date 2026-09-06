# CHK-P002-WP1-DECODE — supplemental executor evidence

- Date: 2026-09-05
- Scope: narrow WP1 decoder-classification repair found by independent review
- Parent contract: main `dev-notes/plans/PLAN-20260809-002-WP1-contract.md`
- Worktree: `D:\code\agent\framework\HydraMind-plan-20260809-002-truth`
- Branch: `codex/plan-20260809-002-truth`
- HEAD: `463822168d8b92716725934f8082d893793dc86d`
- Explicit parent authorization: repair received-body ValueError / RecursionError
  classification; preserve request construction and transport exception boundaries.
- Executor evidence; no independent checkpoint verdict is claimed.

## Finding and result

The real default HTTP transport classified two received HTTP 200 body rejections as
TRANSPORT / retryable=True: a 5000-digit usage integer raises `ValueError`, and a
2000-level nested usage array raises `RecursionError`. The original decode handler
only caught `json.JSONDecodeError`. Independent reproduction before the source fix
yielded **2 failed, 2 passed**, with both failures asserting the wrong failure kind.
The two passing full-pipeline controls established that these errors already failed
the episode; their incorrect retry classification was the defect.

The supplemental production change is exactly one exception-clause replacement in
`src/hydramind/harness/openai_compatible.py::_post_json_sync`:

```python
try:
    parsed = json.loads(raw)
except (ValueError, RecursionError) as exc:
    raise _ResponseDecodeError("completion response body is not valid JSON") from exc
```

`JSONDecodeError` is a ValueError subtype, so existing malformed-JSON behavior stays
covered. The new types are caught only around response-body `json.loads`; request
serialization, Request construction, urlopen, response.read, and UTF-8 handling are
not moved into this catch. Existing `_ResponseDecodeError` projection supplies
ProviderFailure(kind=RESPONSE, retryable=False) with a fixed safe diagnostic.

Final provider-focused regression: **147 passed**. Combined provider/planner,
planning quality, goal binding, API and architecture regression: **317 passed**.
Ruff, changed-source strict mypy, and diff check pass.

## Changed paths for this supplement only

1. `src/hydramind/harness/openai_compatible.py`: the one-clause change above.
2. `tests/contract/test_plan002_provider_truth.py`: six new cases, a shared default
   HTTP provider helper, and reuse of the existing real episode helper for both
   injected-object and default HTTP transport providers.
3. This evidence file.

The Git diff against base also includes the earlier WP1 implementation. It must not
be mistaken for this supplement's production delta. Planner changes are documented
separately in CHK-P002-WP2-PLANNER-evidence.md. No planner, Control, proof, prompt,
state schema, or public API changed during this supplement. No main source edit,
stage, commit, push, or live network operation ran.

## Regression matrix

All received-body cases replace only urllib.urlopen with a BytesIO response. They
use the real default transport, response decoding, provider classification, and,
for the episode cases, real Harness/Orchestrator/Control/Gate execution. The body
includes an otherwise valid tool-only completion before the rejected usage value.

| Test in `tests/contract/test_plan002_provider_truth.py` | Cases | Evidence |
|---|---:|---|
| `test_http200_decoder_rejection_is_nonretryable_response_failure` | 2 | 5000-digit integer / 2000-level array each consume one urlopen call, raise RESPONSE / retryable=False with the fixed safe message, omit the synthetic private wire marker from trace payload, and retain the exact ValueError / RecursionError as the decode cause. |
| `test_http200_decoder_rejection_never_becomes_success` | 2 | One urlopen call; zero tool effects, zero COMPLETE proposals/authorization, no successful node/session. The legitimate FAIL proposal, GateResult and transition authorization are still persisted. |
| `test_transport_rejection_is_not_reclassified_as_decoder_failure` | 2 | ValueError / RecursionError raised by urlopen remain TRANSPORT / retryable=True after one call; original exception identity is retained as the cause. |
| Existing provider truth and backend controls | 141 | Invalid JSON/UTF-8/non-object bodies, valid text/tool-only completion, finish and argument checks, usage/model/reasoning identity, routing, transport and safe-message behavior stay green. |
| Total | **147** | No expected-failure markers introduced. |

## Exact commands and results

Windows PowerShell, cwd the implementation worktree. Python reports 3.12.1,
`sys.get_int_max_str_digits() == 4300`, and `sys.getrecursionlimit() == 1000`.
The tests exercise those real decoder limits without monkeypatching json.loads,
altering interpreter limits, or synthesizing decoder exceptions.

```powershell
$env:PYTHONPATH='src;.'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -c "import sys; print(sys.version); print(sys.get_int_max_str_digits()); print(sys.getrecursionlimit())"
```

Before the source fix, exit 1: **2 failed, 2 passed, 123 deselected in 0.72s**.

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_provider_truth.py -k http200_decoder_rejection -p no:cacheprovider --tb=short
```

After the source fix and final tests, exit 0: **147 passed in 1.33s**.

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_provider_truth.py tests/contract/test_openai_compatible_backend.py -p no:cacheprovider --tb=short
```

Expanded final regression, exit 0: **317 passed in 5.99s**.

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_planner_truth.py tests/orchestration/test_model_goal_planner.py tests/orchestration/test_planning_quality_contract.py tests/contract/test_plan002_provider_truth.py tests/contract/test_openai_compatible_backend.py tests/runtime/test_goal_execution_binding.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m ruff check --no-cache src/hydramind/harness/openai_compatible.py tests/contract/test_plan002_provider_truth.py
```

Ruff: **All checks passed**. Strict mypy, exit 0:
**Success: no issues found in 1 source file**.

```powershell
$decodeCache = Join-Path ([System.IO.Path]::GetTempPath()) ('p002-wp1-decode-mypy-' + [guid]::NewGuid().ToString('N'))
Write-Output $decodeCache
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m mypy --cache-dir $decodeCache src/hydramind/harness/openai_compatible.py
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check -- src/hydramind/harness/openai_compatible.py
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff -- src/hydramind/harness/openai_compatible.py
```

Resolved mypy cache:
`C:\Users\39845\AppData\Local\Temp\p002-wp1-decode-mypy-8c995920b855483e9fb6f3859a0a0700`.
Git reports the usual LF/CRLF conversion notice and no whitespace error.

## Self-review and remaining limits

This is a representation-boundary classification repair. The received bytes are
rejected at their decoder owner, before any normal InvocationResult can be returned.
No Agent decision, retry policy, repair budget, Gate rule, or runtime state ownership
moves into the adapter. The fixed message avoids echoing decoder internals or body
values through the public failure payload. Existing exception cause chains are
preserved for internal diagnostics.

The selected decoder cases depend on the recorded Python limits; this supplement
does not impose new framework-owned JSON size/depth limits or cover process-level
resource exhaustion. Real network services and full-suite acceptance were not run.
The known unchanged seven Windows baseline failures are not repaired or waived.
The parent owns the final independent shared-tree verification before the WP2 gate.
