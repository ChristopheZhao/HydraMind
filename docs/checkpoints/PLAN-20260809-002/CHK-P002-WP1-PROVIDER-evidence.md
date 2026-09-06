# CHK-P002-WP1-PROVIDER — executor evidence

- Date: 2026-09-05
- Plan/slice: PLAN-20260809-002 / WP1 provider truth
- Contract: main `dev-notes/plans/PLAN-20260809-002-WP1-contract.md`
- Prerequisite: parent independently verified CHK-P002-WP0-RED pass
- Base: `463822168d8b92716725934f8082d893793dc86d`
- Worktree: `D:\code\agent\framework\HydraMind-plan-20260809-002-truth`
- Branch: `codex/plan-20260809-002-truth`
- Executor evidence only; checkpoint verdict belongs to parent review.

## Result

The provider's false-success boundary is repaired before it returns InvocationResult.
All provider WP0 RED cases are now ordinary passing assertions. Malformed, inconsistent
or incomplete completions produce existing RESPONSE / retryable=False failures;
real Harness and Control persist the failure path without successful COMPLETE evidence.

- Provider focused: **141 passed in 1.40s**.
- Expanded S4 / PLAN-003 / episode / effect / API / architecture / WP0: **370 passed,
  49 xfailed in 11.97s**.
- Remaining RED are exactly WP2 planner (8), WP2 outcome provenance (10), WP3 proof
  capability (31). Their test markers and production behavior were not changed.
- Ruff passed; strict mypy passed for all 148 source files; diff check passed.
- Production changes are restricted to two provider modules; no Control, Gate, Harness
  orchestration, planner, result-commit, proof-admission or durable model changes.

## Concrete changes

| File / boundary | Change and retained owner |
|---|---|
| `src/hydramind/harness/openai_compatible_support.py::parse_completion` | Checks object/error/choices/message shape; if message.role is supplied, requires assistant. Enforces string-or-null final/reasoning/model fields, nonblank final or valid calls, list-shaped calls with unique IDs and coherent finish reason. Reasoning remains a separate evidence field. |
| `::parse_tool_call` | Requires function-call object, nonblank string ID/name, actual function object and arguments representing a JSON object. Rejects malformed JSON and nested non-finite/non-JSON values. Existing parsed argument objects and reverse tool-name mapping are retained. No argument schema or tool-selection policy is introduced. |
| `::map_stop_reason` | stop/end_turn + text/no calls maps to END_TURN; tool_calls + valid calls maps to TOOL_USE. Missing/unknown/inconsistent finish and length reject. Recognized length is incomplete for the current complete-turn API; no recovery decision or partial-turn state machine is added. |
| `::parse_usage` | Preserves existing normal token projection. Invalid conversions now produce a fixed diagnostic rather than echoing the supplied value. |
| `src/hydramind/harness/openai_compatible.py::_post_json_sync/complete` | Separates received-body UTF-8/JSON/object decoding failures from network transport failures using a private adapter-local exception. They map to the existing RESPONSE category. Existing HTTP status retryability, configuration, timeout, transport behavior and redaction remain intact. |
| `tests/contract/test_plan002_provider_truth.py` | Removes provider RED markers and expands valid/invalid wire, real episode failure, metadata and safe-message controls. Other WP0 files remain unchanged during WP1. |

Source diff at final validation: 2 files, 108 insertions / 52 deletions, including
mechanical Ruff formatting. No public failure enum, provider FSM, durable field,
registry, scheduler or second state store was introduced.

## Test matrix

The provider truth module contains 123 passing cases; the existing provider backend
module supplies 18 additional controls, totaling 141 focused cases.

| Test / cases | Behavior verified |
|---|---|
| `test_invalid_wire_never_becomes_success` / 54 | Real adapter → Harness → Control for error envelope; missing/empty/wrong choices/message; blank/non-string content; reasoning-only or wrong reasoning type; missing/unknown/wrong-type finish; non-assistant explicit role; inconsistent call/finish; malformed/missing/blank call ID/type/function/name/arguments; duplicate IDs; non-object JSON and nested NaN/Infinity; malformed usage/model shape. Each consumes one provider call and zero tools, records FAIL/Gate/transition authority, and has zero COMPLETE proposal/authorization or successful node/session. |
| `test_invalid_wire_has_nonretryable_response_failure` / 54 | The same matrix raises existing ProviderInvocationError with RESPONSE and retryable=False, without normalizing invalid content into a successful result. |
| `test_length_does_not_authorize_success_or_downstream_tool` / 2 | Truncated text and truncated valid-looking tool payload both fail before the tool can execute, with one provider request and no successful proposal/authorization. |
| `test_http200_invalid_json_is_response_failure` / 4 | Only urllib.urlopen is replaced by an in-memory body. Real default transport handles invalid JSON, list/null top-level JSON and invalid UTF-8 as nonretryable RESPONSE failures. |
| `test_valid_response_preserves_real_completion` / 2 | Real text completes in one call; a valid tool-only response executes the declared tool once and a second provider call supplies final content. |
| `test_valid_wire_preserves_reasoning_usage_model_and_tool_arguments` / 3 | stop, end_turn and tool_calls preserve distinct reasoning, actual model/provider identity, all token counts, reverse tool names and structured nested arguments. Tool-only final content remains empty. |
| `test_response_failure_does_not_echo_wire_content` / 4 | Error-envelope, invalid usage, bad arguments and unknown finish failure strings/trace payloads do not echo the private supplied value. |
| Existing `test_openai_compatible_backend.py` / 18 | Routing/model identity, HTTP/network/configuration timeout classification, role payloads, secret redaction, tools and provider runtime classification remain compatible. |

The runtime tests distinguish successful authorization from legitimate failure
handling. They assert no COMPLETE authorization, while requiring a persisted failure
proposal, GateResult and transition-authorization record. They do not require all
Gate authorization fields to be empty or suppress the failure commit chain.

Tool rejection remains mechanical representation validation. Whether a structurally
valid tool is allowed and how its arguments satisfy the real tool schema remain
the existing tool policy/dispatch boundary.

## Exact validation commands

Windows PowerShell, Python 3.12.1; cwd is the isolated worktree.
The earlier WP0 import check confirmed hydramind resolves to this worktree's src.

```powershell
$env:PYTHONPATH='src;.'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_provider_truth.py tests/contract/test_openai_compatible_backend.py -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_proof_truth.py tests/contract/test_openai_compatible_backend.py tests/contract/test_protocol_outcomes.py tests/orchestration/test_model_goal_planner.py tests/orchestration/test_planning_quality_contract.py tests/orchestration/test_execution_harness.py tests/orchestration/test_effect_request_execution.py tests/control/test_child_execution_admission.py tests/control/test_child_execution_commit.py tests/control/test_episode_admission.py tests/control/test_effect_request_identity.py tests/control/test_durable_interaction.py tests/runtime/test_goal_execution_binding.py tests/runtime/test_static_execution_binding.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py -p no:cacheprovider -r fE --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m ruff check --no-cache src/hydramind/harness/openai_compatible_support.py src/hydramind/harness/openai_compatible.py tests/contract/test_plan002_provider_truth.py
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m mypy --cache-dir 'C:\Users\39845\AppData\Local\Temp\p002-wp1-mypy' src/hydramind
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --stat -- src
```

All final validation above ran after the implementation and test corrections.
No live network calls or credentials were used. The tool probe is a registered local
counter handler with actual Control effect admission, not a stubbed gate/validator.
The default HTTP negative path substitutes only the network endpoint response body.

## Implementation reasonableness review

Executor reviewed the two-module production diff before the focused/expanded reruns.
The parent also supplied independent read-only feedback on role consistency, malformed
tool fields, non-finite values, and success-versus-failure authorization; those precise
checks were incorporated without moving any Agent decision.

Verdict for this slice: root-cause boundary repair. The adapter previously invented
empty content/default finish or treated malformed replies as usable evidence. The
current implementation validates the representation once at its owning boundary,
so direct/child execution, planner and verifier consumers all receive the same truthful
result or typed failure. Existing Control/Gate atomic commit remains the only runtime
writer/authorization path. No heuristic quality judgment or fallback output is added.

## Remaining scope and next owner

WP2 still owns outcome source binding, cumulative repair and typed retry. WP3 still
owns actual configured proof-capability admission, including the storage-only and
direct revision entry matrices recorded in WP0. PLAN-001 centralized decision flow,
all-members completion, tie/default semantics and Debate remain untouched.

Full-suite acceptance is reserved for PLAN-002 closure; this targeted gate makes no
claim to repair the parent's seven unchanged Windows baseline failures. No audit data,
portability behavior or checkpoint waiver was modified.

Changes remain uncommitted in the existing isolated worktree. No main files, worktree
topology, Git identity, commit or push were changed by this executor.
Parent now independently reviews the final diff/evidence and emits
CHK-P002-WP1-PROVIDER before authorizing the bounded WP2 slice.
