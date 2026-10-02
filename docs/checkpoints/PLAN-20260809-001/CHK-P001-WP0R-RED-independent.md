# CHK-P001-WP0R-RED — Main-side independent verification

- Date: 2026-09-06T14:31:03Z
- Reviewer: main session (non-executor), WSL, main venv interpreter with `PYTHONPATH=<worktree>/src` (resolution to worktree src verified).
- Worktree: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r`, branch `codex/plan-20260809-001-wp0r`, HEAD `ad3b56e` (= main).
- Executor artifacts read in full: `CHK-P001-WP0R-RED-evidence.md`, `CHK-P001-WP0R-durable-judgment.md` (worktree copies).

## Independent reruns (all from worktree root)

| Command | Executor | Independent | Match |
|---|---|---|---|
| RED module, plain | 9 passed, 23 xfailed | 9 passed, 23 xfailed (14.49s) | yes |
| RED module, `--runxfail` | 23 failed, 9 passed | 23 failed, 9 passed; the 23 failing ids are exactly R-01, R-02×4, R-03×3, R-04, R-05, R-06, R-07×2, R-08×3, R-09×2, R-11a×3, R-11b, R-11c | yes |
| Ruff on both new modules | pass | pass | yes |
| Focused regressions (executor cmd 4+5 unioned, 11 suites) | 111 + 154 | 243 passed | yes |
| `git diff --stat -- src` | empty | empty | yes |
| `git status --porcelain` | 2 test files + checkpoint dir untracked | same | yes |

## Contract conformance review (WP0R RED contract §8–§11)

- Production path: every case is driven through `OrchestratorAgent.run_session` with a recording subclass of the production `HydraMindExecutionHarness`, a scripted provider and an admission spy installed by instance attribute on the Control plane. No scheduler strategy is called as a primary assertion. PASS.
- Causal assertions: R-02 asserts `worker_effects == (target,)` against what the coordinator said; R-04 asserts the trajectory and who consumed worker_a's result; R-05 asserts zero worker effects after conclude and Control acceptance of completion; R-07 asserts the first resumed effect. No source-string or fixture-count assertions. PASS.
- No pre-baked schema: the coordinator's scripted content is JSON-shaped (`{"assignment": {...}}` / `{"conclude": ...}`) but no test asserts on a parsed field name; pass conditions are actor sets, orders, seed senders, durable counts and status. PASS.
- `src/` untouched; no existing test modified; one new RED module plus one support module (allowed by contract §9). PASS.
- R-10 sentinel is green on both recipes and checks admission→child harness→gate→commit for every model effect, with lease liveness at effect time. PASS.
- xfail(strict) reasons name the production site (file:line) that produces the wrong trajectory. PASS.

## Deviations (executor evidence §7) — reviewer position

1. R-07/R-08 built on DELEGATION/COORDINATOR: accepted; it is the only base recipe where the coordinator speaks before a worker, and the resume path under test is protocol-independent.
2. R-08 "stale" folded into R-07(b): accepted; the contract's stale case is behaviourally identical on this base.
3. R-05 Control half calls `commit_interaction_result` directly over a real gated partial interaction: accepted; it is the exact call site the executor uses and the loop cannot reach it on the base.
4. R-11(b) observation via a module-level spy wrapping `team_invocation_result` (calls the real function): accepted as an observation seam; not a src change. WP1 may replace it with a proper assertion once the wire payload stops reporting a free-text winner.
5. Finding: `default_report_builder` re-serialises JSON-shaped child output, losing literal text. Recorded for WP2 (decision_digest source). Not a WP0R defect.

## Durable-sufficiency judgment — reviewer position

- The five binding questions are each answered "no" with a RED trace as evidence; the zero-new-field mapping table is convincing (in_reply_to is post-hoc, kernel recipients/metadata are ephemeral and undurable, request_digest is input identity not causation).
- Proposal: one new field `DurableInteraction.decisions: tuple[DurableCoordinationDecision, ...]` holding one new frozen typed model, written only by Control atomically with the coordinator turn commit, with `in_reply_to` reused for the return edge and consumption derived (not stored). This is within the contract's "one typed immutable coordination fact inside the existing aggregate" gate: one aggregate field, one type, no FSM/registry/ledger. ACCEPTED as the WP2 input, with two constraints carried forward: (a) the completion-rule replacement for adaptive coordinator interactions is WP2 scope and must keep static recipes (BROADCAST/PIPELINE/VOTE) on the existing all-members rule; (b) the projection that parses `kind/target` must fail closed with zero writes on missing/malformed output (no default), consistent with R-03.
- Nothing implemented. Verified: `git diff -- src` empty.

## Verdict input

All contract done signals observed. No auto-fix needed. Recommend `pass`; next scope limited to drafting WP1 contract for owner acceptance.
