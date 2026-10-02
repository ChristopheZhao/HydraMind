# CHK-P001-ACCEPT-v2 — Full-suite baseline comparison (per test id)

- Date: 2026-09-27T12:37:17Z
- Base: `main@ad3b56e`; New: frozen worktree `codex/plan-20260809-001-wp0r` (HEAD d79937a + uncommitted WP4a/WP4b)
- Method: junit XML per run, per-id status compare, both environments.

## Summary

| Env | Base | New | Added | Removed | Status changed | Failed set |
|---|---|---|---|---|---|---|
| WSL Linux (.venv py3.11) | {'passed': 1440, 'failed': 1} | {'passed': 1533} | 156 | 64 | 1 | base 1 (S1 audit) → new 0 |
| Windows native (.venv-wp2 py3.12.1 via interop) | {'passed': 1434, 'failed': 7} | {'passed': 1526, 'failed': 7} | 156 | 64 | 0 | identical 7 ids |

Added and removed id sets identical across environments: added equal = True, removed equal = True.

## Added ids by module (156) — attribution

| Module | Count | Attribution |
|---|---|---|
| `tests.control.test_plan001_coordination_decision` | 59 | WP2a/WP2b/WP4a/WP4b Control decision, G-01 probe, leaf/roster/mode tests (59) |
| `tests.orchestration.test_plan001_wp0r_red` | 28 | WP0R RED matrix, hub migrated to orchestrator (28; 4 collect params removed by owner decision) |
| `tests.contract.test_protocol_semantics_invariants` | 20 | WP4a structural invariants (20) |
| `tests.orchestration.test_plan001_wp1_planner_ingestion` | 13 | WP1 A + WP4b orchestration-axis (13) |
| `tests.mas.test_capability` | 10 | WP1 D / WP2b D1-a / WP4b envelope = 3 declared pairs |
| `tests.orchestration.test_plan001_wp2b_ownership` | 9 | WP2b/WP4b ownership e2e (9) |
| `tests.mas.test_contracts` | 5 | WP1 D / WP4b: no coordinator_id, orchestration mode validators |
| `tests.orchestration.test_collaboration_runtime` | 5 | WP2a/WP4a/WP4b facts-view runtime tests |
| `tests.orchestration.test_collaboration` | 4 | WP1 D / WP2b / WP4b fail-closed and orchestrator-hub cases |
| `tests.contract.test_protocol_outcomes` | 2 | WP1 B/C replacements |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | WP1 D / WP4b prompt advertises executed modes + orchestration field |

## Removed ids by module (64) — attribution

| Module | Count | Attribution |
|---|---|---|
| `tests.kernel.test_kernel_scheduler` | 26 | WP1 D debate + WP2b delegation + WP4a kernel deletion |
| `tests.mas.test_capability` | 9 | debate/delegation/coordinator envelope tests replaced |
| `tests.mas.test_contracts` | 9 | debate rounds / delegation / coordinator_id validators removed |
| `tests.kernel.test_kernel_contracts` | 8 | WP4a kernel deletion |
| `tests.orchestration.test_collaboration` | 5 | debate/delegation/coordinator-member cases replaced |
| `tests.contract.test_protocol_outcomes` | 2 | back-compat + deterministic tie winner removed (WP1) |
| `tests.kernel.test_kernel_boundaries` | 2 | WP4a (DEV-26 replaced by invariant (b)) |
| `tests.contract.test_plan002_outcome_truth` | 1 | producer-forgery case tied to coordinator member, replaced (WP4b) |
| `tests.orchestration.test_collaboration_runtime` | 1 | handoff-threading test replaced |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | advertises-all-modes replaced |

## Status changes

- WSL: one — `tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid` fails on main and passes in the linked worktree; file unmodified; environmental (Git view of the linked worktree), identical to acceptance v1. Not claimed.
- Windows: zero. The 7 pre-existing failures (S1 audit; 2 CLI process; 3 p0 acceptance script; 1 tools registry) fail identically on main and worktree. Not fixed, not waived; outside PLAN-001.

## Verdict input

Every added/removed id attributable to a WP ledger (WP0R, WP1, WP2a/b, WP4a/b); no unexplained status change; no new failure in either environment.
