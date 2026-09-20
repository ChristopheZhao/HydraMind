# CHK-P001-ACCEPT — Full-suite baseline comparison (per test id)

- Date: 2026-09-12T03:39:11Z
- Base: `main@ad3b56e`; New: frozen worktree `codex/plan-20260809-001-wp0r`
- Method: junit XML per run, per-id status compare (`passed|failed|xfailed|skipped`), both environments.

## Summary

| Env | Base | New | Added | Removed | Status changed | Failed set |
|---|---|---|---|---|---|---|
| WSL Linux (.venv py3.11) | {'passed': 1440, 'failed': 1} | {'passed': 1545} | 135 | 31 | 1 | base 1 (S1 audit) → new 0 |
| Windows native (.venv-wp2 py3.12.1, via interop) | {'passed': 1434, 'failed': 7} | {'passed': 1538, 'failed': 7} | 135 | 31 | 0 | identical 7 ids |

Added and removed id sets are identical across the two environments: added equal = True, removed equal = True.

## Added ids by module (135) — attribution

| Module | Count | Attribution |
|---|---|---|
| `tests.control.test_plan001_coordination_decision` | 55 | WP2a/WP2b new Control module (55) |
| `tests.orchestration.test_plan001_wp0r_red` | 32 | WP0R RED module (32, all green after WP2b) |
| `tests.orchestration.test_plan001_wp1_planner_ingestion` | 12 | WP1 group A positive/repair cases (12) |
| `tests.mas.test_capability` | 10 | WP1 D / WP2b D1-a replacements (debate/delegation rejected, envelope minus both) |
| `tests.orchestration.test_plan001_wp2b_ownership` | 10 | WP2b ownership e2e (10) |
| `tests.kernel.test_kernel_scheduler` | 5 | WP2a "never takes next actor from scheduler" x3 + WP2b replacements |
| `tests.orchestration.test_collaboration_runtime` | 4 | WP2a/WP2b replacements of the handoff test |
| `tests.contract.test_protocol_outcomes` | 2 | WP1 B/C replacements (no options never valid; tie no winner) |
| `tests.mas.test_contracts` | 2 | WP1 D / WP2b D1-a replacements (no rounds semantics; delegation validator gone) |
| `tests.orchestration.test_collaboration` | 2 | WP1 D / WP2b D1-a replacements (debate/delegation fail closed) |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | WP1 D replacement (executed modes, not debate) |

## Removed ids (31) — attribution

All 31 are debate/delegation/back-compat/tie/workers-first tests deleted or replaced under the WP1 (groups B, C, D) and WP2 (coordinator-first, D1-a) ledgers:

- `tests.contract.test_protocol_outcomes::test_member_vote_record_back_compat_any_nonempty_is_valid`
- `tests.contract.test_protocol_outcomes::test_tie_is_explicit_with_deterministic_winner`
- `tests.kernel.test_kernel_scheduler::test_coordinator_schedules_workers_first_then_coordinator_last`
- `tests.kernel.test_kernel_scheduler::test_debate_rejects_invalid_rounds_before_scheduler[-1]`
- `tests.kernel.test_kernel_scheduler::test_debate_rejects_invalid_rounds_before_scheduler[0]`
- `tests.kernel.test_kernel_scheduler::test_debate_rejects_invalid_rounds_before_scheduler[True]`
- `tests.kernel.test_kernel_scheduler::test_debate_rejects_invalid_rounds_before_scheduler[bad]`
- `tests.kernel.test_kernel_scheduler::test_debate_respects_rounds_metadata`
- `tests.kernel.test_kernel_scheduler::test_debate_round_robins_members_for_default_two_rounds`
- `tests.kernel.test_kernel_scheduler::test_debate_visible_messages_include_full_transcript`
- `tests.kernel.test_kernel_scheduler::test_delegation_schedules_delegator_first_then_delegates`
- `tests.kernel.test_kernel_scheduler::test_select_strategy_returns_debate_for_debate_protocol`
- `tests.kernel.test_kernel_scheduler::test_select_strategy_returns_delegation_for_delegation_protocol`
- `tests.mas.test_capability::test_all_per_axis_values_are_now_executed[protocol0]`
- `tests.mas.test_capability::test_all_per_axis_values_are_now_executed[protocol1]`
- `tests.mas.test_capability::test_all_per_axis_values_are_now_executed[protocol2]`
- `tests.mas.test_capability::test_all_per_axis_values_are_now_executed[protocol3]`
- `tests.mas.test_capability::test_all_per_axis_values_are_now_executed[protocol4]`
- `tests.mas.test_capability::test_executed_envelope_equals_full_enums`
- `tests.mas.test_capability::test_require_executed_team_passes_for_debate_after_s100`
- `tests.mas.test_contracts::test_debate_rounds_metadata_defaults_and_accepts_positive_integer`
- `tests.mas.test_contracts::test_debate_rounds_metadata_must_be_positive_integer[-1]`
- `tests.mas.test_contracts::test_debate_rounds_metadata_must_be_positive_integer[0]`
- `tests.mas.test_contracts::test_debate_rounds_metadata_must_be_positive_integer[1]`
- `tests.mas.test_contracts::test_debate_rounds_metadata_must_be_positive_integer[True]`
- `tests.mas.test_contracts::test_delegation_requires_coordinator_topology_and_identity`
- `tests.orchestration.test_collaboration::test_debate_honors_explicit_rounds_metadata`
- `tests.orchestration.test_collaboration::test_debate_runs_rounds_with_every_member_reading_transcript`
- `tests.orchestration.test_collaboration::test_delegation_runs_delegator_first_then_delegates`
- `tests.orchestration.test_collaboration_runtime::test_coordinator_runtime_marks_handoff_and_threads_worker_outputs`
- `tests.orchestration.test_planner_prompt_envelope::test_planner_prompt_advertises_all_modes_after_s100`

## Status changes

- WSL: exactly one — `tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid` failed on main, passed in the worktree. The test file is unmodified; the test compares tracked S1 audit manifests against Git data and behaves differently in the linked worktree's Git view. Recorded as environmental since WP1; NOT claimed as a fix.
- Windows: zero status changes. The 7 pre-existing failures (S1 audit; 2 CLI process; 3 p0 acceptance script; 1 tools registry allowlisted process) fail identically on main and worktree — same ids, same assertions (see full-pytest.txt). Not fixed, not waived; outside PLAN-001 scope.

## Verdict input

Every added/removed id is attributable to a WP ledger; no unexplained status change; no new failure in either environment.
