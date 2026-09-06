# CHK-P002-WP2-OUTCOME — executor evidence

- Date: 2026-09-05
- Parent slice: PLAN-20260809-002 / WP2 outcome and retry integrity
- This executor owns outcome provenance only; planner/retry is a separate executor.
- Contract: main `dev-notes/plans/PLAN-20260809-002-WP2-contract.md`
- Prerequisite: parent recorded CHK-P002-WP1-PROVIDER pass.
- Worktree: `D:\code\agent\framework\HydraMind-plan-20260809-002-truth`
- Branch/base: `codex/plan-20260809-002-truth` / `463822168d8b92716725934f8082d893793dc86d`
- This file is execution evidence, not a checkpoint verdict.

## Result

Outcome provenance's ten original WP0 RED cases are ordinary passing assertions.
The expanded outcome module has **118 passed in 3.41s**. The final outcome/S4/native
team/restart/PLAN-003/API/architecture regression has **309 passed in 10.39s**.
Ruff passes; strict mypy passes for all **149 source files**; Git diff check passes.

The source repair validates existing admitted and committed facts before either first
aggregate commit or completed replay. No new RuntimeSession/durable field, state store,
routing mechanism, model call, Gate policy, scheduling owner or business decision was added.

## Owned changes

| File | Boundary / change |
|---|---|
| `src/hydramind/control/session_durable_interactions.py` | Reuses and strengthens committed-child validation: deterministic interaction/turn/attempt IDs, original and per-turn parent existence/node identity, complete child proposal, outcome digest/report binding, validated GateResult/proposal/policy, full message identity/content. Runs these checks on completed replay too. Strictly snapshots caller aggregate values and revalidates stored replay schema before equality. |
| `src/hydramind/control/interaction_result_binding.py` | New 108-line Control-local pure helper. Resolves persisted node TeamSpec and compares interaction kind/team/mode/topology/members/workspace. Validates report producer against the member role. Compares exact Coordinator output or the entire shared-MAS-derived VoteOutcome. Rejects required omission, wrong/extra typed output, absent options and tied votes without an admitted decision. |
| `tests/contract/test_plan002_outcome_truth.py` | Genuine persisted TeamSpec and real Control admission/child GateResult fixtures; original RED removal and expanded first/replay/no-write/SQLite/alias matrix. |
| `tests/control/test_durable_interaction.py` | Fixture now persists its actual TeamSpec before executor invocation; vote positive declares explicit options. Existing assertions about full content, version, restart, duplicate delivery and failed child behavior stay intact. |
| `tests/orchestration/test_s4_owner_boundary_red.py` | The successful team fixture now admits its TeamSpec. Pre-effect claim/lease/Harness assertions are unchanged. |
| `tests/orchestration/test_interaction_resume.py` | Team and subagent fixtures persist their actual execution config before run/restart. Existing zero-reexecution and recovery tests remain intact. |
| `tests/orchestration/test_collaboration.py` | Vote positives declare actual options. The old alpha-first tie-success expectation is replaced by the accepted fail-closed tie expectation. No Debate test or choreography change. |

Tracked source delta is 118 additions / 71 deletions in the existing Control module,
including local formatting; the pure helper adds 108 lines. Prior WP1 provider files
and the other WP2 executor's planner files remain present in this shared worktree but
were not edited by this outcome task.

## Executable matrix

All cases below run through ControlPlane / SessionService with stored sessions.
Fixture children use real pre-effect admission and consume_child_execution_outcome,
not stubbed admission/Gate/result validators. Store mutation in negative setup models
contradictory persisted facts; snapshots are taken after that setup and before the
commit under test.

| Test function in test_plan002_outcome_truth.py | Cases | Evidence |
|---|---:|---|
| `test_first_commit_rejects_forged_aggregate_without_any_session_write` | 5 | Fabricated summary/coordinator identity/tally/ballot/wrong type rejected; full-session equality. |
| `test_conflicting_completed_replay_preserves_complete_session` | 2 | Forged Coordinator or vote replay rejected without any stored change. |
| `test_aggregate_rechecks_admitted_source_on_first_and_replay` | 6 | Missing/wrong admitted team and contradictory full message checked on first and replay. |
| `test_bound_aggregate_round_trips_sqlite_and_replay_is_exact` | 2 | Both protected types retain exact SQLite state and idempotent replay. |
| `test_real_team_episode_sqlite_restart_does_not_reinvoke_agents` | 2 | Actual Orchestrator team execution, valid typed result, fresh SQLite service/Agent, zero repeated model calls and unchanged full session. |
| `test_damaged_source_is_rejected_before_first_and_replay_write` | 54 | 27 corruptions × first/replay: interaction/session/original-parent identity, team/mode/topology/member order/workspace, team disguised as subagent with omitted required result, turn/parent/attempt/digest/outcome/Gate policy/authorization, message ID/interaction/sender/role/index/count, repeated turn, wrong report role/node and blueprint digest. |
| `test_required_typed_outcome_cannot_be_omitted_or_malformed` | 16 | Two types × first/replay × missing/both/schema version/schema bool. |
| `test_collect_and_subagent_need_no_typed_aggregation_and_reject_injection` | 4 | Legal untyped completion/replay and rejected protected-type injection for both non-protected paths. |
| `test_unproven_vote_decision_fails_closed` | 2 | Missing explicit options and tied majority; full-session equality. |
| `test_invalid_ballots_preserve_no_winner_without_inventing_success` | 1 | Exact invalid records, empty tally, winner=None/count=0; fabricated winner/tally rejected. |
| `test_accepted_nested_vote_payloads_have_no_external_alias_to_durable_result` | 1 | Mutating caller, returned aggregate, as_payload nested ballot, or fetched session cannot contaminate stored truth. |
| `test_every_vote_fact_is_bound_to_committed_ballots` | 20 | Winner/count/arbitration/tie/tied options/raw/canonical/valid/invalid/tally-bool × first/replay. |
| `test_sqlite_reopen_rejects_damaged_completed_source_without_write` | 1 | Cross-interaction full message after disk reopen blocks exact-payload replay. |
| `test_replay_revalidates_stored_schema_even_when_python_equality_matches` | 2 | Persisted schema_version=True cannot compare equal to legitimate version 1 and bypass validation. |

These sum to 118 cases. The seven initial passing controls are retained; new
positive controls add legal COLLECT/subagent replay, explicit no-winner preservation
and external-alias isolation. Negative paths consistently assert whole stored session
JSON equality (including version, timestamps, messages and outcome).

## Architectural reasonableness review

- Agent decisions remain Agent-owned. Control checks exact Coordinator output; it
  neither synthesizes a summary nor decides assignment, next member or adaptive conclude.
- DurableTurn.agent_id is the member identity; admitted report.agent_id is the actual
  delegation role. They are checked against their respective persisted TeamSpec fields,
  not incorrectly equated. Real Orchestrator positive tests use different lead/coordinator
  identity/role values and pass.
- Vote validation reuses only shared MAS canonicalization/tally helpers. Control imports
  no Orchestration aggregation strategy and creates no new tie/arbitration policy.
- Protected source cardinality requires one committed turn per declared member to avoid
  ambiguous static aggregation. It does not alter COLLECT's existing repeated-turn behavior
  or implement/reopen Debate. General all-members completion is not advertised as adaptive.
- All-invalid ballots may yield an accurately bound winner=None result. WP2 does not decide
  whether a business workflow should continue or add a parent-session completion policy.
  Existing successful child authority remains mandatory; corrupted/missing Gate authority
  is rejected. This cannot fabricate a winner or override a child failure.
- Existing blueprint, child outcome/digest, GateResult, durable turn, full message and
  typed aggregate facts are sufficient: **zero durable schema increments**.
- A strict snapshot is necessary because model_copy and mutable nested dicts can escape
  Pydantic construction guarantees; Python True == 1 cannot establish schema truth.

The executor reviewed production and fixture diffs before final focused/expanded runs.
Changes resolve the upstream result trust boundary rather than adding downstream fallbacks.

## Exact commands and results

PowerShell cwd is the isolated worktree; Python 3.12.1. Main .venv supplies only the
interpreter/dependencies. PYTHONPATH selects this worktree's source and tests.

```powershell
$env:PYTHONPATH='src;.'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest tests/contract/test_plan002_outcome_truth.py -q -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest tests/contract/test_plan002_outcome_truth.py tests/control/test_durable_interaction.py tests/control/test_child_execution_commit.py tests/control/test_child_execution_admission.py tests/control/test_episode_admission.py tests/control/test_interaction_turn_lease.py tests/orchestration/test_s4_owner_boundary_red.py tests/orchestration/test_interaction_resume.py tests/orchestration/test_collaboration.py tests/orchestration/test_collaboration_runtime.py tests/orchestration/test_collaboration_events.py tests/orchestration/test_collaboration_member.py tests/contract/test_protocol_outcomes.py tests/runtime/test_goal_execution_binding.py tests/runtime/test_static_execution_binding.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py -q -p no:cacheprovider --tb=short
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m pytest tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_proof_truth.py -q -p no:cacheprovider --tb=short -r fE
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m ruff check --no-cache src/hydramind/control/session_durable_interactions.py src/hydramind/control/interaction_result_binding.py tests/contract/test_plan002_outcome_truth.py tests/control/test_durable_interaction.py tests/orchestration/test_s4_owner_boundary_red.py tests/orchestration/test_interaction_resume.py tests/orchestration/test_collaboration.py
& 'D:\code\agent\framework\HydraMind\.venv-wp2\Scripts\python.exe' -m mypy --cache-dir 'C:\Users\39845\AppData\Local\Temp\p002-wp2-outcome-mypy' src/hydramind
git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check
```

Results in order: 118 passed (3.41s); 309 passed (10.39s); 198 passed / 31 xfailed
(2.51s); Ruff all checks passed; mypy 149 files clean; diff check exit 0.
The adjacent three-file run was a read-only shared-worktree snapshot after the other
executor's planner/retry changes: remaining RED are exactly WP3 proof capability (31).
No provider/planner/proof file was edited by this outcome task.

## Handoff / limits

Stop at WP2 checkpoint. Parent independently reviews the outcome and planner/retry
evidence together and emits CHK-P002-WP2-INTEGRITY; WP3 was not started here.
This is not full-suite closure and does not waive or fix the parent's seven pre-existing
Windows baseline failures. PLAN-001 Agent governance, capability honesty, Debate and
all new framework/state abstractions remain out of scope.

All changes remain uncommitted in the existing worktree. No main tree files, Git index,
commit, push, Git identity, worktree topology or permission configuration were changed.
