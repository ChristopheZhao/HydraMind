# CHK-P001-ACCEPT-v4 — Scoped acceptance evidence after WP4a/b/c/d (main session, read-only)

- Date: 2026-10-02T04:09:42Z; Plan `PLAN-20260809-001`; final acceptance on the post-WP4d frozen tree
- Frozen tree: worktree `HydraMind-plan-20260809-001-wp0r`, HEAD `d79937a` + uncommitted WP4a/WP4b/WP4c/WP4d
- Snapshot: `CHK-P001-ACCEPT-v4-source-snapshot.json` — 62 files; re-verified after all steps: 0 changed

## RED terminal state and modules (WSL, worktree src)
| Module | Result |
|---|---|
| `test_plan001_wp0r_red.py` `--runxfail` | 27 / 27 |
| coordination 64 · wp2b 9 · invariants 22 · s4 11 | pass |

## Full-suite baseline comparison (two environments)
See `CHK-P001-ACCEPT-v4-baseline-diff.md` (+ per-env JSON) and `CHK-P001-ACCEPT-v4-full-pytest.txt`.

| Env | main@ad3b56e | worktree | added / removed / status changed |
|---|---|---|---|
| WSL Linux | 1440 / 1 failed | 1485 / 0 failed | 170 / 126 / 1 (S1 audit environmental) |
| Windows native | 1434 / 7 failed | 1478 / 7 failed | 170 / 126 / 0 (identical 7 ids) |

## Static checks
Ruff pass; mypy --strict 150 files clean; git diff --check clean.

## Scope and shape (vs main@ad3b56e)
- Executed envelope: modes {team}; pairs {(team,broadcast),(team,pipeline)}; aggregations {collect, coordinator_summary}; arbitrations {coordinator, none}; autonomous = orchestrator turn via `CollaborationProtocol.orchestration`.
- Durable: `DurableCoordinationDecision` (+`context_refs`), `DurableInteraction.decisions` added; `DurableProtocolOutcome.vote` removed; `kernel/` deleted; `coordinator_id`/COORDINATOR removed; `vote_options` removed.
- WP4d: orchestrator seed carries durable message ids; autonomous sub-agent seed = assign + context_refs only; interaction kind derived from admitted node; declared recipes enablement-gated at admission; first-claim conflicts unmasked.
- Out of scope untouched: harness/, gating/, memory/, planning.py, planning_invocation.py, agent.py, goal_agent.py, agent_invocation.py and friends. Prior accepted deviations: `agent_execution.py` (+12 WP2a), `planning_payloads.py` (WP1/WP4b).
- Net src vs branch HEAD d79937a: ≈ −455 (WP4a −247, WP4b +65, WP4c −348, WP4d ≈ +75).
- DP-20260815-001 unchanged.

## Independent review
`docs/checkpoints/PLAN-20260809-001/CHK-P001-ACCEPT-v4-review.json`: accept, no gaps; criteria a–h and i–vii pass.

## Not covered by this plan (→ PLAN-20261002-001)
Per-assignment acceptance contract (child gate policy, quality feedback to orchestrator, PENDING → human gate); harness end-contract unification (ExplicitSubmit) and policy inheritance; ContextAssembler and memory PROMPT_AFFECTING reflow; wire payload binding to durable outcome; report-builder reshaping; instruction/tool defaults; `max_loop`; loop unification (E1/E2); ADR-0008 pointer; pre-existing Windows 7 failures and S1 audit baseline.
