# CHK-P001-WP1-BOUNDARY — Main-side independent verification

- Date: 2026-09-09T16:22:24Z
- Reviewer: main session (non-executor), WSL, main venv interpreter with `PYTHONPATH=<worktree>/src`.
- Worktree: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` @ `ad3b56e` (uncommitted WP0R + WP1 changes).
- Executor evidence read in full: `CHK-P001-WP1-BOUNDARY-evidence.md` (worktree).

## Independent reruns

| Command | Executor | Independent | Match |
|---|---|---|---|
| RED module plain | 16 passed, 16 xfailed | 16 passed, 16 xfailed | yes |
| RED module `--runxfail` | 16 failed = R-01..R-08 | R-01 ×1, R-02 ×4, R-03 ×3, R-04, R-05, R-06, R-07 ×2, R-08 ×3 = 16; no R-09/R-11 id fails | yes |
| Full suite | 1458 passed, 16 xfailed, 0 failed | 1458 passed, 16 xfailed (83.5s) | yes |
| Ruff src+tests | pass | pass | yes |
| mypy --strict src | 149 clean | 149 clean | yes |
| `git diff --stat -- src` | 9 files, +114/−129 | same | yes |
| control/ harness/ gating/ diff | none | none | yes |

## Source review (contract §2 groups, §6 negative cases)

- A: `planning_payloads.py` requires role, execution_mode and an explicit four-axis protocol for model output; no inference; `planning.py` untouched (existing semantic_repair except already catches the new ValueErrors; PLAN-002 budget intact); `planning_contracts.py` defaults kept because `PlanTaskSpec` is also built from GoalSpec.suggested_tasks / workflow nodes — consistent with the accepted "model-output ingestion only" boundary. Planner prompt states the requirement. New `test_plan001_wp1_planner_ingestion.py` (12) covers explicit-projects, per-axis missing, repair-once-then-fail-closed, budget 0. PASS.
- B: back-compat branch removed; `valid = bool(canonical) and canonical in allowed`; unreferenced `member_vote()` helper deleted; Control untouched. PASS.
- C: tie → `winner=None`, `winner_count=0`, `tie=True`, `tied_options` kept. `commit_interaction_result` moved inside the existing try so a Control rejection flows through the same except (interaction_failed event + `fail_interaction`) and the original exception is re-raised; completion events now fire only after Control accepts. Verified by diff; R-11(c) green. PASS.
- D: DEBATE removed from `EXECUTED_MODES` and the pair set; `DebateStrategy`, dispatch entry, `debate_rounds`/`DEFAULT_DEBATE_ROUNDS` and validator branch deleted; enum value retained so DEBATE can be named and rejected; prompt derives from the sets. No Debate behavior added; DP-20260815-001 untouched. PASS.

## Deviations — reviewer position

1. `src/hydramind/kernel/__init__.py` (−2 lines, `DebateStrategy` re-export) is outside the literal whitelist. It is export-only and a necessary consequence of deleting the class (the package would fail to import otherwise); same nature as the `mas/__init__.py` allowance. ACCEPTED; whitelist amended post hoc in this review, not silently.
2. `test_r09_debate_team_run_produces_zero_child_effects` body changed beyond marker removal because admission now rejects before a hub exists; it still asserts zero actors and additionally asserts the rejection names debate. Strengthened, not weakened. ACCEPTED.
3. 41 scripted-planner fixtures across runtime/cli/integration/quality tests gained `execution_mode: direct` (and `role` where absent). These are model-output fixtures and the assertions under test are unchanged; the ledger (evidence §5) itemises every file. ACCEPTED as a legitimate consequence of A. PLAN-003 RED markers in `test_execution_sot_wp0_red.py` untouched (fixture only) — verified by reading the diff stat and the executor's note.
4. Public API snapshot: `DebateStrategy` entry removed from `hydramind.kernel`. Intentional, documented. ACCEPTED.
5. `test_s1_audit_core` passes in the worktree while failing on main (historical manifest mismatch); file unmodified. Environmental, not WP1. Noted.

## Verdict input

All WP1 done signals observed; R-01..R-08 remain the exact WP2 boundary. Recommend `pass`; next scope limited to drafting the WP2 contract for owner acceptance.
