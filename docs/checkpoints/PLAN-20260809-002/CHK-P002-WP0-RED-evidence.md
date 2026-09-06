# CHK-P002-WP0-RED — executor evidence

- Date: 2026-09-05
- Plan: PLAN-20260809-002
- Slice: WP0 executable RED only
- Contract: main worktree `dev-notes/plans/PLAN-20260809-002-contract.md`
- Preflight: main worktree `dev-notes/plans/PLAN-20260809-002-readonly-evidence.md`
- Base: `463822168d8b92716725934f8082d893793dc86d`
- Worktree: `D:\code\agent\framework\HydraMind-plan-20260809-002-truth`
- Branch: `codex/plan-20260809-002-truth`
- Executor artifact; no checkpoint verdict is claimed here.

## Result

100 new executable cases: **26 positive/protected controls, 74 exact expected RED**.
All RED markers use `xfail(strict=True, raises=AssertionError)`; fixture exceptions,
collection errors, and unexpected passes are not accepted as RED.
Running with `--runxfail` produced **74 failed, 26 passed in 3.88s**, exit 1.
Every failure is an assertion on the admitted result, invocation count, error category,
or absent rejection described below.

Expanded selected regression: **187 passed, 74 xfailed in 10.64s**, exit 0.
Ruff passes; strict mypy passes for 148 source files.
Production `src/` has zero diff; existing test files were not changed.
No commit, push, network request, live provider credential, or new durable field was used.

## Execution environment and exact commands

Windows PowerShell, Python 3.12.1 from the existing main-worktree virtual environment.
Import check printed
`D:\code\agent\framework\HydraMind-plan-20260809-002-truth\src\hydramind\__init__.py`;
the editable installation did not redirect execution to main source.

```powershell
$env:PYTHONPATH='src;.'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_proof_truth.py --runxfail -p no:cacheprovider --tb=short
```

Expanded regression, executed after final test formatting:

```powershell
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest -q tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_proof_truth.py tests/contract/test_openai_compatible_backend.py tests/contract/test_protocol_outcomes.py tests/orchestration/test_model_goal_planner.py tests/orchestration/test_planning_quality_contract.py tests/control/test_child_execution_commit.py tests/control/test_durable_interaction.py tests/runtime/test_goal_execution_binding.py tests/runtime/test_static_execution_binding.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py -p no:cacheprovider -r fE --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m ruff check --no-cache tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_proof_truth.py
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m mypy --cache-dir 'C:\Users\39845\AppData\Local\Temp\p002-wp0-mypy' src/hydramind
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --name-only -- src
```

`git diff --check` passed for tracked differences; new test files were checked by Ruff.
The source-diff command returned no paths. The four new test modules and this evidence
are uncommitted additions. Test cache writes were disabled; temporary SQLite/artifact
fixtures use pytest's temporary directory. The first Ruff invocation attempted a
worktree cache write and was denied; the final check used `--no-cache` and passed.

## Executable RED and positive matrix

Node IDs below are relative to `tests/contract/`; parameter identifiers are stable.

| Module / test | RED / controls | Actual baseline and required boundary |
|---|---:|---|
| `test_plan002_provider_truth.py::test_invalid_wire_never_becomes_success` | 10 / 0 | HTTP200 error, missing/empty choices, missing message, empty final, reasoning-only, missing/unknown finish, tool finish without calls, stop with calls all reach completed. Real provider → Harness → Control emits/authorizes COMPLETE. The stop-with-tool case also runs the registered tool. |
| `::test_invalid_wire_has_nonretryable_response_failure` | 10 / 0 | The same invalid wire inputs return an InvocationResult after one adapter call. Required: existing RESPONSE, retryable=False. |
| `::test_length_does_not_authorize_success_or_downstream_tool[text/tool]` | 2 / 0 | Text truncation completes; truncation with a valid tool call runs the tool then completes after the scripted final response. Required: no successful proposal/authorization/node/session and no downstream tool. |
| `::test_http200_invalid_json_is_response_failure[not JSON/[]/null]` | 3 / 0 | Real default transport and JSON decoding, with only urllib.urlopen replaced by an in-memory HTTP body. Currently classified TRANSPORT, retryable=True; required RESPONSE, retryable=False. |
| `::test_valid_response_preserves_real_completion[text/tool-only]` | 0 / 2 | Text completes with one model call, zero tools; legal tool-only response executes one registered effect and finishes with a second call. Reverse mapping from probe_touch to probe.touch is exercised. |
| `test_plan002_planner_truth.py::test_syntax_and_semantic_repairs_share_one_operation_cap` | 2 / 4 | initial/revise cap=1 each perform three calls and two repairs. cap=0 stops after one request; cap=2 succeeds after three calls with repair_count=2. |
| `::test_only_explicit_retryable_provider_failure_is_retried` | 4 / 4 | initial/revise retryable=False and unknown RuntimeError each invoke twice and succeed. Explicit True retries once; cancellation propagates after one call. |
| `::test_new_operation_receives_its_own_budget` | 0 / 2 | Each of two initial/revise operations uses its own one-repair budget and reports two calls. |
| `::test_retryable_failure_stops_at_declared_limit` | 0 / 2 | Persistent explicit retryable failure stops at three calls for max_invoke_retries=2, independently for initial/revise. |
| `::test_transport_retry_does_not_regrant_logical_repair_budget` | 2 / 2 | Interleaved retries plus syntax and semantic repair cause five calls for cap=1/retries=1 (upper bound four). cap=2 succeeds with two retries, two repairs, five calls. |
| `test_plan002_outcome_truth.py::test_first_commit_rejects_forged_aggregate_without_any_session_write` | 5 / 0 | Actual persisted TeamSpec and two real gated child commits precede caller-forged summary/producer, tally/ballot, and wrong outcome mode. All are persisted; whole-session JSON changes, including updated_at and interaction outcome. |
| `::test_aggregate_rechecks_admitted_source_on_first_and_replay` | 5 / 1 | Missing/wrong admitted team is accepted both first time and completed replay. Changed durable message content is already rejected on first commit, but accepted on completed replay. Corruption is injected only through a store fixture; validation and Control writes remain real. |
| `::test_conflicting_completed_replay_preserves_complete_session` | 0 / 2 | Existing conflict comparison rejects changed Coordinator/Vote result; full session JSON, timestamps, versions, messages and outcome remain equal. |
| `::test_bound_aggregate_round_trips_sqlite_and_replay_is_exact` | 0 / 2 | Coordinator and explicit-options/no-tie Vote from gated child facts survive SQLite reload and exact idempotent replay with full session equality. |
| `::test_real_team_episode_sqlite_restart_does_not_reinvoke_agents` | 0 / 2 | Real Orchestrator→recursive Harness→Control team execution invokes two Agents, persists their outcome, then a fresh Orchestrator/provider reopens SQLite with zero calls and full session equality. |
| `test_plan002_proof_truth.py::test_unsupported_obligation_rejected_before_task_effect` | 27 / 0 | Nine unsupported obligations through static file, direct Orchestrator and queued-goal entry. Static/direct each consume one task call after admission; queued-goal consumes one planner call and persists an unsupported plan. Required rejection is before any affected task effect, allowing the necessary planner call. |
| `::test_revision_rejects_unsupported_proof_without_session_mutation` | 2 / 0 | Real model revision adds acceptance_criteria or missing.verifier to an admitted goal. No rejection; future test requires complete session equality and exactly the two planner calls (initial plus revision). |
| `::test_direct_api_without_runner_cannot_admit_obligation` | 2 / 0 | Direct Orchestrator with verifier_runner=None admits artifact/semantic obligations. Recognizing a built-in obligation name does not prove that a runner is configured. |
| `::test_supported_configured_producers_can_finish[exists/containment/semantic]` | 0 / 3 | Existing artifact, containment and enabled Agent rubric pass real Gate authorization. Semantic path includes an actual scripted verifier invocation. |
| **Total** | **74 / 26** | All new cases collected and executed. |

The nine proof cases are quality.min_length, quality.required_sections,
quality.reference_urls, quality.image_refs, quality.local_image_refs,
task.acceptance_criteria, task.negative_cases, missing.verifier, and an explicit
artifact.semantic.clarity requirement whose rubric is disabled.

Success authorization counts refer only to COMPLETE proposals; a legitimate FAIL
proposal and its authorization remain permitted. A performed provider call or a
failed execution attempt is not confused with successful task completion.

## First-error call map and decision ownership

| Boundary | First incorrect fact / owner-preserving repair seam |
|---|---|
| Provider representation | `harness/openai_compatible_support.py::parse_completion/map_stop_reason` supplies empty objects, final content from reasoning and successful finish defaults. `harness/openai_compatible.py::_post_json_sync/complete` misclassifies decoded response errors as transport. Adapter validates wire representation and reports typed failure; it never chooses task strategy. |
| Planner resources | `orchestration/planning_invocation.py::repair_planner_json/invoke_provider`, called from both `planning.py::initial_plan/revise_plan`, grants syntax and semantic repair separately and retries all Exceptions. Existing operation diagnostics can enforce the declared bound without changing Agent-produced plans. |
| Aggregate trust | `control/session_durable_interactions.py::commit_durable_interaction_result` validates child readiness then persists caller aggregation, while completed replay exits before source revalidation. Control must validate admitted team and actual child content, not produce a Coordinator summary. |
| Proof capability | Workflow/task admission currently validates structure; default runner capability is assembled in `runtime_verification.py`. `gating/evaluators/verifier_feedback.py` later catches coverage mismatch. Admission must reject unsupported mandatory obligations while preserving this Gate protection. |

The fixture setup uses Control child admission/consumption and actual GateResult;
no outcome validator, gate, Control admission/commit, or proof validator is stubbed.
Provider injection is confined to deterministic transport or scripted ModelProvider.
The Coordinator summary positive is exactly the committed lead Agent output.
Vote positives use admitted explicit options and unanimous yes, so no historical
alpha-first tie or missing-options policy is taken as an architectural oracle.

## Durable sufficiency

- The production TeamSpec is already in node.config.mas_team with matching team ID,
  mode, topology and member identities. A full Orchestrator-produced team can be
  reopened and replayed from SQLite without new fields.
- DurableTurn already stores admitted child outcome, digest and committed GateResult.
  DurableMessage contains full sender/content/turn/interaction identity. The protected
  aggregation can be checked against these facts; caller projections are not authority.
- DurableProtocolOutcome already carries the committed aggregate for exact replay.
  Revalidating the source before both first commit and completed replay requires no
  second result ledger. Existing full-session conflict atomicity is a positive control.
- ProviderFailure already expresses RESPONSE and retryability. Planner diagnostics
  already record attempts/retries/repairs per operation; these are local resource
  counters, not a new durable session budget.
- TaskContract, its quality/semantic declarations, the configured runner and existing
  verifier provenance/GateResult provide the capability boundary inputs.

**No new RuntimeSession field is justified by WP0.** The observed defects are missing
checks or failure to consume existing facts. PLAN-003 workflow/profile authority,
Control single-writer atomic commit, and S4 child admission/Gate protections remain intact.

## Limits and follow-on required checks

- WP0 proves the selected real paths above, not all possible malformed vendor payloads.
  WP1 must complete its tool-shape, usage/model identity and redaction regression matrix.
- Proof WP0 executed static-file, direct Orchestrator, queued goal and Agent goal revision.
  Storage-only SessionService static/goal create and direct static revision entry matrices
  remain explicit WP3 acceptance work; sharing validate_workflow_blueprint does not mean
  those entrypoints have already been tested here.
- No predicate is introduced to decide Agent strategy, adaptive next worker, conclude,
  missing ballot options or tie arbitration. Existing all-members completion is only
  the closed S4 fixture prerequisite and is not claimed to satisfy PLAN-001 adaptive design.
- Debate choreography, registry, routing DSL, provider FSM, outbox, new durable fields,
  compatibility shims and second SoT remain outside scope.
- Full-suite acceptance is deferred until production repair closes. The parent independently
  reran unchanged Windows main and reported 1005 passed / 7 baseline failures (S1 historical
  audit plus six Windows portability cases). This executor did not alter those tests/data,
  declare them waived, or present the targeted regression as a full-suite pass.
- Early local fixture mistakes (tool declaration/handler shape, missing team execution mode,
  missing goal admission callback, nested instead of advertised planner task fields) were
  corrected before the final run. None is counted as a project RED. A first-commit
  wrong-message case that already rejects was kept as a passing protection case.

Next owner: parent checkpoint review consumes this evidence, emits CHK-P002-WP0-RED,
then may advance to the prepared WP1 provider contract if that gate passes.
