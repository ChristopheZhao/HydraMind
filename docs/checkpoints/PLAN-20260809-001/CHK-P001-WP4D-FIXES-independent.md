# CHK-P001-WP4D-FIXES — Main-side independent verification

- Date: 2026-10-02T03:47:28Z; Reviewer: main session (non-executor), WSL, main venv with `PYTHONPATH=<worktree>/src`.
- Worktree: `HydraMind-plan-20260809-001-wp0r` @ `d79937a` + uncommitted WP4a/b/c/d.

| Check | Executor | Independent | Match |
|---|---|---|---|
| RED `--runxfail` | 27/27 | 27 passed | yes |
| coordination + wp2b + invariants | 64 + … | 95 passed | yes |
| focused (coordination, wp2b, invariants, collaboration_member, child admission/commit, s4) | — | 130 passed (before item 5); s4 11 passed (after) | yes |
| Ruff / mypy --strict / diff --check | clean | clean / 150 / clean | yes |
| Out-of-scope dirs vs main (harness, gating, memory, planning.py, agent.py, agent_invocation.py) | untouched | 0 diff | yes |

## Fix conformance (WP4 contract §2 WP4d items 1–5)
1. R8: `MESSAGE_ID_HEADER_TEMPLATE = "[message id: {id}]"`; `orchestrator_seed_message` renders Control's `durable_message_id` as a header on every committed message in the orchestrator's seed; prompt restricts `context_refs` to header ids; wp2b three-decision test proves the round trip (hub reads id → assign names it → Control accepts → target seed holds the message verbatim). PASS.
2. R5: `member_seed_messages`: autonomous sub-agent = exactly assign + context_refs originals; orchestrator and declared members keep the node task; R-06 and wp2b assert full (role, sender, content) seed sets. PASS.
3. G-02: `admitted_interaction_kind(team)` derived from the admitted node; `start_durable_interaction` rejects a disagreeing caller label with `DurableInteractionConflictError` before the aggregate exists; `admitted_team_spec` lost its kind argument; both probe directions tested. PASS — G-02 closed.
4. G-03: `_assert_enabled` unconditional for every admitted team; dead electorate clause deleted (grep 0); invariant regex extended; one-enabled_slots-call-per-admission spy over three recipes; reserved-id / repeated-member / PIPELINE-out-of-order probes rejected before any effect. PASS — G-03 closed.
5. Unmasking: `fail_interaction` wrapped in `except KeyError: pass` only for the missing-aggregate case; the original conflict error re-raises unchanged; production-path test asserts the conflict error (not KeyError) and `durable_interactions == {}`. PASS. Reviewer v4 is asked to confirm no other exception is swallowed.

## Accepted deviation
29 existing test ids received team-node fixtures because the strict kind derivation made "team"-labelled interactions on plain nodes illegal (premise migration, assertions preserved; ledger in evidence). Reviewer v4 samples ≥ 6.

## Verdict input
All five items verified; recommend `pass`; acceptance v4 (snapshot 62 files, dual-env, independent review) running.
