# CHK-P001-ACCEPT-v3 — Full-suite baseline comparison (per test id)

- Date: 2026-09-27T14:02:49Z
- Base: `main@ad3b56e`; New: frozen worktree `codex/plan-20260809-001-wp0r` (HEAD d79937a + uncommitted WP4a/WP4b/WP4c)
- Method: junit per run, per-id status compare, both environments.

## Summary

| Env | Base | New | Added | Removed | Status changed | Failed set |
|---|---|---|---|---|---|---|
| WSL Linux | {'passed': 1440, 'failed': 1} | {'passed': 1472} | 157 | 126 | 1 | base 1 (S1 audit) → new 0 |
| Windows native (interop) | {'passed': 1434, 'failed': 7} | {'passed': 1465, 'failed': 7} | 157 | 126 | 0 | identical 7 ids |

Added/removed id sets identical across environments: True / True.

## Added ids by module (157)

| Module | Count | Attribution |
|---|---|---|
| `tests.control.test_plan001_coordination_decision` | 59 | WP2a/2b/4a/4b Control 决策、G-01 探针、叶子/roster/模式测试（59） |
| `tests.orchestration.test_plan001_wp0r_red` | 27 | WP0R RED，hub 迁至 orchestrator；R-11 vote 用例迁为“声明即拒绝”（27） |
| `tests.contract.test_protocol_semantics_invariants` | 17 | WP4a 结构不变量（17，WP4c 去掉 3 条 vote 参数化） |
| `tests.mas.test_capability` | 14 | WP1 D / WP4b / WP4c：DEBATE、DELEGATION、VOTE/MAJORITY 声明即拒绝，包络 = team×{broadcast,pipeline} |
| `tests.orchestration.test_plan001_wp1_planner_ingestion` | 13 | WP1 A + WP4b orchestration 轴（13） |
| `tests.orchestration.test_plan001_wp2b_ownership` | 9 | WP2b/4b ownership e2e（9） |
| `tests.mas.test_contracts` | 5 | WP4b/4c：无 coordinator_id、无 vote 校验器、orchestration 模式校验 |
| `tests.orchestration.test_collaboration` | 5 | WP1/2b/4b/4c fail-closed 与 orchestrator hub 用例 |
| `tests.orchestration.test_collaboration_runtime` | 5 | WP2a/4a/4b facts-view runtime |
| `tests.acceptance.test_negative_acceptance` | 1 | WP4c：负例 (a) 迁为 VOTE 声明 fail closed |
| `tests.contract.test_protocol_outcomes` | 1 | WP4c：“vote surface is gone” |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | WP1 D/4b/4c prompt 只广告执行包络 |

## Removed ids by module (126)

| Module | Count | Attribution |
|---|---|---|
| `tests.contract.test_plan002_outcome_truth` | 42 | WP4c：全部 [vote] 与 both-* 用例删除；[coordinator] 用例保留 |
| `tests.kernel.test_kernel_scheduler` | 26 | WP1 debate + WP2b delegation + WP4a kernel 删除 |
| `tests.contract.test_protocol_outcomes` | 15 | WP1 B/C + WP4c vote 模型删除 |
| `tests.mas.test_contracts` | 12 | debate rounds / delegation / coordinator_id / vote 校验器删除 |
| `tests.mas.test_capability` | 10 | debate/delegation/coordinator/vote 包络用例替换 |
| `tests.kernel.test_kernel_contracts` | 8 | WP4a kernel 删除 |
| `tests.orchestration.test_collaboration` | 7 | debate/delegation/coordinator 成员/vote 用例替换 |
| `tests.kernel.test_kernel_boundaries` | 2 | WP4a（DEV-26 由不变量 (b) 取代） |
| `tests.acceptance.test_negative_acceptance` | 1 | WP4c 负例 (a) 替换 |
| `tests.control.test_durable_interaction` | 1 | WP4c vote outcome durable 用例删除 |
| `tests.orchestration.test_collaboration_runtime` | 1 | handoff 线程测试替换 |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | advertises-all-modes 替换 |

## Status changes

- WSL: one — S1 audit historical baseline fails on main, passes in the linked worktree; file unmodified; environmental (as in v1/v2). Not claimed.
- Windows: zero; the 7 pre-existing failures identical on both sides. Not fixed, not waived; outside PLAN-001.

## Verdict input

Every added/removed id attributable to a WP ledger (WP0R, WP1, WP2a/b, WP4a/b/c); no unexplained status change; no new failure in either environment.
