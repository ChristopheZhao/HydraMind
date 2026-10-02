# CHK-P001-ACCEPT-v2 — Scoped acceptance evidence after WP4 (main session, read-only)

- Date: 2026-09-27T12:37:17Z
- Plan: `PLAN-20260809-001`; acceptance per WP3 contract steps, re-run on the post-WP4 frozen tree per WP4 contract §4
- Frozen tree: worktree `HydraMind-plan-20260809-001-wp0r`, HEAD `d79937a` (WP0R..WP2b committed) + uncommitted WP4a/WP4b
- Snapshot: `CHK-P001-ACCEPT-v2-source-snapshot.json` — 55 files under src/tests/docs/architecture; re-verified after all steps: 0 changed

## RED terminal state and new modules (WSL, worktree src)
| Module | Result |
|---|---|
| `test_plan001_wp0r_red.py` plain / `--runxfail` | 28 / 28 (32 → 28: collect-on-autonomous parametrizations removed by owner decision 2026-09-19) |
| coordination decision 59 · wp2b ownership 9 · protocol-semantics invariants 20 · wp1 ingestion 13 | all pass |

## Full-suite baseline comparison (two environments)
See `CHK-P001-ACCEPT-v2-baseline-diff.md` (+ per-env JSON) and `CHK-P001-ACCEPT-v2-full-pytest.txt`.

| Env | main@ad3b56e | worktree | added / removed / status changed |
|---|---|---|---|
| WSL Linux | 1440 / 1 failed | 1533 / 0 failed | 156 / 64 / 1 (S1 audit environmental flip, as in v1) |
| Windows native (via interop) | 1434 / 7 failed | 1526 / 7 failed | 156 / 64 / 0 (identical 7 ids) |

Added/removed id sets identical across environments; all attributed.

## Static checks
Ruff `src tests`: pass. mypy `--strict src`: 150 files, no issues. `git diff --check`: clean.

## Scope
- `git diff --stat ad3b56e -- src`: 24 files (+1187/−908) plus new `mas/coordination_decision.py`, `mas/protocol_semantics.py`, `builtin_prompts/orchestrator.py`; `hydramind/kernel` deleted.
- Out of scope untouched vs main: harness/, gating/, planning.py, planning_invocation.py, agent.py, goal_agent.py, goal_agent_factory.py, goal_session_state.py, verification.py, control/verifier_contracts.py, control/execution_profile.py. `agent_execution.py` (+12, WP2a pass-through) and `planning_payloads.py` (WP1 ingestion + WP4b orchestration axis) are prior accepted deviations.
- Durable models: `DurableCoordinationDecision` (incl. `context_refs`) and `DurableInteraction.decisions` only. No Registry/Ledger/StateMachine/Strategy/Handoff/Outbox/Manifest classes added. `TeamSpec.coordinator_id` and `CollaborationTopology.COORDINATOR` removed; `CollaborationProtocol.orchestration` added.
- `docs/deferred-plans/active/DP-20260815-001.md` unchanged (md5 79931b91…).
- Vocabulary: no "recursion"/"depth"/"coordinator agent"/"planner agent" as design terms in edited sections; "Recursive child execution" in 40 §6 is the S4 harness term.

## Independent non-executor review
`docs/checkpoints/PLAN-20260809-001/CHK-P001-ACCEPT-v2-review.json` (main worktree); verdict recorded in the gate.

## Not covered by this plan (explicit)
1. VOTE tie: Control refuses completion with no enabled arbitration action; lands FAILED. Design choice pending (undecided-completes vs enabled arbitration decision).
2. Orchestrator prompt does not surface committed message ids; `context_refs` usable via the deterministic id scheme only.
3. No round/turn budget on the autonomous loop; FAILED-only rule documented, no trigger.
4. Declared-recipe admission is completion-gated only (HEAD behavior).
5. Decentralized coordination: next phase (DP-20260815-001).
6. Pre-existing Windows-native 7 failures and the S1 audit historical baseline.
