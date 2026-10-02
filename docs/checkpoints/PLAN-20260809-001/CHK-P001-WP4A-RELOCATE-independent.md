# CHK-P001-WP4A-RELOCATE — Main-side independent verification

- Date: 2026-09-26T15:01:28Z
- Reviewer: main session (non-executor), WSL, main venv with `PYTHONPATH=<worktree>/src`.
- Worktree: `HydraMind-plan-20260809-001-wp0r` @ `d79937a` (WP0R..WP2b committed; WP4a uncommitted). Two executors (first cut off after the src side; second finished tests, invariants, G-01, evidence).

## Independent reruns

| Command | Executor | Independent | Match |
|---|---|---|---|
| RED module plain / `--runxfail` | 32 / 32 | 32 / 32 | yes |
| coordination decision + wp2b ownership + invariants | 56 + 10 + 20 | 86 passed | yes |
| Full suite | 1536 passed / 0 failed | 1536 passed (49s) | yes |
| Ruff / mypy --strict / diff --check | clean / 149 / clean | same | yes |
| Per-id collection diff vs HEAD d79937a (temp detached checkout, collect-only) | −30 kernel ids, +20 invariants, +1 G-01 | removed: kernel_boundaries 2, kernel_contracts 8, kernel_scheduler 20; added: invariants 20, coordination_decision 1 | yes, exact |
| Net src lines | −247 | tracked +550/−1242 = −692, new modules +445 → −247 | yes |
| `src/hydramind/kernel` | deleted | absent; no `hydramind.kernel` import anywhere (one docstring mention in the invariants test) | yes |
| mas imports control/orchestration/harness/runtime | none | grep 0 | yes |
| Protocol arithmetic in control/ or orchestration/ | none | grep 0 (`producer_turn_index ± n`, `turn_index ± n`, `decisions[-1]`, `latest_decision(`, `acted_agent_ids(`) | yes |
| Out-of-scope dirs (harness, gating, planning*, agent.py, goal_agent.py) | untouched | 0 | yes |
| New durable fields | `context_refs` only | `context_refs` only | yes |

## Design-ruling conformance (discussion card C1–C9, D1–D5; contract §2 WP4a 1–8)

- C1 placement: `mas/protocol_semantics.py` (enabled_slots, reply_target, admissible_decision, is_complete, outcome_source) and `mas/coordination_decision.py` (parser/digest). PASS.
- C2 neutral inputs: `ProtocolFacts` NamedTuples of turns/messages/decisions + `CollaborationProtocol` values; no `DurableInteraction`/`SessionService` parameters; invariant (c) enforces. PASS.
- C3/D1 derived consumption and reply edge: `_consumed` = a COMPLETED target turn whose `reply_target` equals the assign's producer message id; Control writes `in_reply_to` from `_derived_reply_target` and re-checks on replay; store index appears only in error text. PASS.
- C4 outcome source unified: `interaction_result_binding` uses `outcome_source`; the orchestration "last coordinator result" path is gone. PASS.
- C5/G-01: `start_durable_interaction` reads the protocol from `admitted_team_spec` and cross-checks the caller label at first admission; probe test (worker at turn 0 under a "broadcast" label on a TEAM/COORDINATOR node → rejected, zero writes) passes. PASS — G-01 closed.
- C6 Control keeps identity/lease/idempotency/atomic write/digest/`_assert_coordination_facts`. PASS.
- C7 stop-rules: no Strategy/dispatch/ledger/FSM/DSL; only the `context_refs` field and the moved enums as type changes; net lines ≤ 0; functions read decisions, follower turns, acted set. PASS.
- D2 declared recipes: BROADCAST/VOTE multi-element enabled sets; runtime picks the first declared member (`next_turn`), PIPELINE singleton. PASS.
- D3 visibility private in orchestration, reading `context_refs` from the fact (no content re-parse). PASS.
- D4 `context_refs` on `DurableCoordinationDecision`. PASS.
- Item 8 invariants (a)–(d): 20 ids pass; (b) also asserts the four consumer modules import the mas functions (DEV-26 successor). PASS.

## Accepted deviations
1. Static-recipe admission remains completion-gated only (HEAD behavior) — behavior preservation was the WP4a goal; tightening is WP4b's mode-annotation work if wanted.
2. Two ADR-0007 "kernel" quotes in `test_architecture_invariants.py` left for WP4b's doc rewrite.
3. Orchestration-internal signatures changed (runtime ctor takes `facts`; scheduled turn carries `turn_index`) — internal, ledgered.
4. VOTE tie deadlock (N1) untouched per contract.

## Verdict input
All WP4a done signals observed; behavior preserved on every causal test; structure now machine-guarded. Recommend `pass`; next scope WP4b (hub lift) in the same worktree under the accepted WP4 contract.
