# CHK-P001-ACCEPT-v3 — Scoped acceptance evidence after WP4a/b/c (main session, read-only)

- Date: 2026-09-27T14:02:49Z; Plan `PLAN-20260809-001`; acceptance per WP3 contract steps re-run on the post-WP4 frozen tree (WP4 contract §4 incl. WP4c item 5)
- Frozen tree: worktree `HydraMind-plan-20260809-001-wp0r`, HEAD `d79937a` + uncommitted WP4a/WP4b/WP4c
- Snapshot: `CHK-P001-ACCEPT-v3-source-snapshot.json` — 61 files (src/tests/docs/architecture/examples); re-verified after all steps: 0 changed

## RED terminal state and modules (WSL, worktree src)
| Module | Result |
|---|---|
| `test_plan001_wp0r_red.py` plain / `--runxfail` | 27 / 27 |
| coordination decision 59 · wp2b 9 · protocol-semantics invariants 17 · mas · protocol_outcomes | 117 passed |

## Full-suite baseline comparison (two environments)
See `CHK-P001-ACCEPT-v3-baseline-diff.md` (+ per-env JSON) and `CHK-P001-ACCEPT-v3-full-pytest.txt`.

| Env | main@ad3b56e | worktree | added / removed / status changed |
|---|---|---|---|
| WSL Linux | 1440 / 1 failed | 1472 / 0 failed | 157 / 126 / 1 (S1 audit environmental, as v1/v2) |
| Windows native | 1434 / 7 failed | 1465 / 7 failed | 157 / 126 / 0 (identical 7 ids) |

## Static checks
Ruff pass; mypy --strict 150 files clean; git diff --check clean.

## Scope
- Executed envelope: modes {team}; pairs {(team,broadcast),(team,pipeline)}; aggregations {collect, coordinator_summary}; arbitrations {coordinator, none}; autonomous = orchestrator hub via `orchestration` field. DEBATE, DELEGATION, VOTE/MAJORITY, COORDINATOR topology: declared-but-rejected or removed.
- `grep -rn -i vote src`: 3 enum values + 3 deletion-note lines; no tally/ballot/tie/electorate logic.
- Out of scope untouched vs main: harness/, gating/, planning.py, planning_invocation.py, agent.py, goal_agent.py, agent_invocation.py, goal_agent_factory.py, goal_session_state.py, verification.py, control/verifier_contracts.py, control/execution_profile.py. Prior accepted deviations: `agent_execution.py` (+12 WP2a pass-through), `planning_payloads.py` (WP1 + WP4b orchestration axis).
- Durable: `DurableCoordinationDecision` (+`context_refs`) and `DurableInteraction.decisions` added; `DurableProtocolOutcome.vote` removed; `kernel/` deleted; `coordinator_id`/COORDINATOR removed; `CollaborationProtocol.orchestration` added; `vote_options` removed.
- Net src vs branch HEAD d79937a: −530 (WP4a −247, WP4b +65 accepted, WP4c −348).
- DP-20260815-001 unchanged.

## Independent review
`docs/checkpoints/PLAN-20260809-001/CHK-P001-ACCEPT-v3-review.json` (main worktree); verdict in gate.

## Not covered by this plan
1. G-02 (v2): caller `interaction_kind` label still selects whether Control consults the admitted team; not production-reachable.
2. G-03 (v2): declared-recipe admission completion-gated only (HEAD behavior).
3. Orchestrator prompt does not surface committed message ids for `context_refs`.
4. Autonomous loop `max_loop` budget: to be configured (YAML / runtime profile), admitted with the session, enforced at Control admission → FAILED; no hardcoded default.
5. ADR-0008 body still says "Coordinator Agent" without an amendment pointer.
6. Pre-existing Windows-native 7 failures and the S1 audit baseline.
