# CHK-P001-ACCEPT — Scoped acceptance evidence (executor side = main session, read-only)

- Date: 2026-09-12T03:39:55Z
- Plan: `PLAN-20260809-001` / WP3 acceptance per `dev-notes/plans/PLAN-20260809-001-WP3-contract.md` (accepted 2026-09-12)
- Frozen tree: worktree `HydraMind-plan-20260809-001-wp0r`, branch `codex/plan-20260809-001-wp0r`, HEAD = base `ad3b56e`, all changes uncommitted
- Snapshot: `CHK-P001-ACCEPT-source-snapshot.json` — 44 changed/new files under src/tests/docs/architecture, SHA256 taken before step 2 and re-verified after step 7 (0 changed)

## Step 2 — RED terminal state and new modules (WSL, worktree src)

| Module | Result |
|---|---|
| `tests/orchestration/test_plan001_wp0r_red.py` (plain and `--runxfail`) | 32 passed / 32 passed |
| `test_plan001_wp1_planner_ingestion.py` + `tests/control/test_plan001_coordination_decision.py` + `test_plan001_wp2b_ownership.py` | 77 passed (12 + 55 + 10) |

## Step 3 — Full-suite baseline comparison (two environments)

See `CHK-P001-ACCEPT-baseline-diff.md` (+ per-env JSON) and `CHK-P001-ACCEPT-full-pytest.txt`.

| Env | main@ad3b56e | worktree | added / removed / status changed |
|---|---|---|---|
| WSL Linux, main .venv py3.11 | 1440 passed / 1 failed | 1545 passed / 0 failed | 135 / 31 / 1 (S1 audit historical baseline flips to pass in the linked worktree; file unmodified; environmental, not claimed) |
| Windows native, .venv-wp2 py3.12.1 (invoked via WSL interop, `sys.path.insert(0,'src')`, import path verified) | 1434 passed / 7 failed | 1538 passed / 7 failed | 135 / 31 / 0 (identical 7 failing ids = PLAN-002 acceptance baseline) |

Added/removed id sets identical across environments; every id attributed to a WP0R/WP1/WP2 ledger.

## Step 4 — Static checks (worktree)

- Ruff `src tests --no-cache`: All checks passed.
- mypy `--strict src`: 150 source files, no issues.
- `git diff --check`: clean.

## Step 5 — Scope

- `git diff --stat -- src`: 17 files, +1158/−292, plus new `orchestration/coordination_projection.py`. Attribution: WP1 (planning_payloads, protocol_outcomes, capability, contracts, scheduler debate removal, planner prompt, collaboration_interaction, collaboration_team commit-in-try, kernel/__init__); WP2a (interaction_state fact+parser, session_durable_interactions rules, interaction_result_binding, control_plane/session_service/agent_execution/collaboration_member pass-through, collaboration_runtime/collaboration_team decision loop, scheduler adaptive fail-closed, coordination_projection); WP2b (runtime visibility, in_reply_to, resume, D1-a delegation removal in capability/contracts/scheduler/kernel init, planner prompt).
- Out of scope untouched (0 diff): harness/, gating/, planning.py, planning_contracts.py, planning_invocation.py, agent.py, goal_agent.py, goal_agent_factory.py, goal_session_state.py, verification.py, control/verifier_contracts.py, control/workflow_contract.py, control/execution_profile.py.
- Durable models: only `DurableCoordinationDecision` (new frozen type) and `DurableInteraction.decisions`; `DurableTurn`/`DurableMessage` unchanged (`in_reply_to` pre-existed). No Registry/Ledger/StateMachine/Handoff/Outbox/Manifest classes added (grep on added lines).
- `docs/deferred-plans/active/DP-20260815-001.md` unchanged (md5 79931b91…).

## Step 6 — Independent non-executor architecture review

Artifact: main worktree `docs/checkpoints/PLAN-20260809-001/CHK-P001-ACCEPT-review.json` (criteria a–e). Verdict recorded in the gate.

## Step 7 — Acceptance schema

This file carries base SHA, commands (see full-pytest.txt and gate.json), exit codes/counts, snapshot, attribution, and the review reference. Snapshot re-verified after all steps: 0 files changed.

## Not covered by this plan (explicit, for follow-up)

1. Coordinator prompt does not expose committed message ids; `context_refs` are usable only via the deterministic `msg-<interaction>-<turn>-<sender>` scheme. Inline relay works.
2. The adaptive loop has no round/turn budget cap; the FAILED-only rule is documented, not exercised.
3. Kernel `CoordinatorStrategy.visible_messages` still returns () for workers; relay is derived in the runtime from decisions.
4. Debate remains deferred (DP-20260815-001); VOTE remains a static ballot recipe.
5. Seven Windows-native pre-existing failures and the S1 audit historical baseline are outside this plan.
