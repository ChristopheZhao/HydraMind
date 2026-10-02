# CHK-P001-ACCEPT-v4 — Full-suite baseline comparison (per test id)

- Date: 2026-10-02T04:09:42Z
- Base: `main@ad3b56e`; New: frozen worktree `codex/plan-20260809-001-wp0r` (HEAD d79937a + uncommitted WP4a/b/c/d)

## Summary

| Env | Base | New | Added | Removed | Status changed | Failed set |
|---|---|---|---|---|---|---|
| WSL Linux | {'passed': 1440, 'failed': 1} | {'passed': 1485} | 170 | 126 | 1 | base 1 (S1 audit) → new 0 |
| Windows native (interop) | {'passed': 1434, 'failed': 7} | {'passed': 1478, 'failed': 7} | 170 | 126 | 0 | identical 7 ids |

Added/removed id sets identical across environments: True / True.

## Added ids by module (170)

| Module | Count | Attribution |
|---|---|---|
| `tests.control.test_plan001_coordination_decision` | 64 | WP2a/2b/4a/4b/4d：Control 决策、G-01/G-02 探针、叶子/roster/模式、G-03 探针（64） |
| `tests.orchestration.test_plan001_wp0r_red` | 27 | WP0R RED，hub=orchestrator，R-11 vote 迁为声明即拒绝（27） |
| `tests.contract.test_protocol_semantics_invariants` | 22 | WP4a/4d 结构不变量（22） |
| `tests.mas.test_capability` | 14 | DEBATE/DELEGATION/VOTE 拒绝、包络 = team×{broadcast,pipeline} |
| `tests.orchestration.test_plan001_wp1_planner_ingestion` | 13 | WP1 A + WP4b orchestration 轴 |
| `tests.orchestration.test_plan001_wp2b_ownership` | 9 | WP2b/4b/4d ownership e2e，含 context_refs 往返 |
| `tests.orchestration.test_collaboration_runtime` | 6 | facts-view runtime、hub 规格、id 头行 |
| `tests.mas.test_contracts` | 5 | 无 coordinator_id/vote 校验器，orchestration 模式校验 |
| `tests.orchestration.test_collaboration` | 5 | fail-closed 与 orchestrator hub 用例 |
| `tests.acceptance.test_negative_acceptance` | 1 | VOTE 声明 fail closed |
| `tests.contract.test_protocol_outcomes` | 1 | vote surface is gone |
| `tests.orchestration.test_collaboration_member` | 1 | WP4d R5 seed 规则 |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | prompt 只广告执行包络 |
| `tests.orchestration.test_s4_owner_boundary_red` | 1 | WP4d 第 5 项：首次 claim 冲突不被掩盖 |

## Removed ids by module (126)

| Module | Count | Attribution |
|---|---|---|
| `tests.contract.test_plan002_outcome_truth` | 42 | WP4c vote 用例删除，[coordinator] 保留 |
| `tests.kernel.test_kernel_scheduler` | 26 | WP1/2b/4a kernel 删除 |
| `tests.contract.test_protocol_outcomes` | 15 | WP1/4c vote 模型删除 |
| `tests.mas.test_contracts` | 12 | debate/delegation/coordinator_id/vote 校验器删除 |
| `tests.mas.test_capability` | 10 | 包络用例替换 |
| `tests.kernel.test_kernel_contracts` | 8 | WP4a |
| `tests.orchestration.test_collaboration` | 7 | 成员制/vote 用例替换 |
| `tests.kernel.test_kernel_boundaries` | 2 | WP4a（DEV-26 由不变量取代） |
| `tests.acceptance.test_negative_acceptance` | 1 | 负例 (a) 替换 |
| `tests.control.test_durable_interaction` | 1 | vote durable 用例删除 |
| `tests.orchestration.test_collaboration_runtime` | 1 | handoff 测试替换 |
| `tests.orchestration.test_planner_prompt_envelope` | 1 | advertises-all-modes 替换 |

## Status changes

- WSL: one — S1 audit historical baseline (environmental, as v1–v3). Not claimed.
- Windows: zero; the 7 pre-existing failures identical. Not fixed, not waived.

## Verdict input

Every added/removed id attributable (WP0R, WP1, WP2a/b, WP4a/b/c/d); no unexplained status change; no new failure.
