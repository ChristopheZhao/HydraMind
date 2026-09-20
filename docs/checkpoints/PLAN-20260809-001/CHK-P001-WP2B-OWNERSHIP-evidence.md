# CHK-P001-WP2B-OWNERSHIP — Evidence (executor)

- Plan: `PLAN-20260809-001`
- Slice: WP2b — worker visibility (relay-by-reference), `in_reply_to` return edge, resume from decisions (R-07 premise migration), D1-a DELEGATION removal with RED-case migration, docs (contract `dev-notes/plans/PLAN-20260809-001-WP2-contract.md`, accepted 2026-09-10, D1-a)
- Base SHA: `ad3b56e` (`docs(checkpoint): record PLAN-002 execution truth gates`)
- Worktree / branch: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` / `codex/plan-20260809-001-wp0r` (uncommitted WP0R + WP1 + WP2a + WP2b; nothing staged, committed or pushed)
- Interpreter: `PYTHONPATH=<worktree>/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python` (`hydramind.__file__` verified as `<worktree>/src/hydramind/__init__.py`)
- Prerequisite gates: `CHK-P001-WP0R-RED` (pass), `CHK-P001-WP1-BOUNDARY` (pass), `CHK-P001-WP2A-FACT` (pass; full-suite baseline 1523 passed / 3 xfailed / 0 failed)
- Owned R-IDs: R-06, R-07(a), R-07(b). R-10 ×2 and every control stay green.
- Date: 2026-09-11

## 1. Areas A–E (files / lines, before → after)

| Area | File:lines | Before (WP2a) | After (WP2b) |
|---|---|---|---|
| A. Worker visibility | `orchestration/collaboration_runtime.py:49-60` (`RecordedDecision.context_refs`), `:119-207` (`seed_from_durable` re-reads `context_refs` from the producer message; reloads `in_reply_to`), `:240-249` (`next_turn` branches: hub → all messages; worker → `_worker_visible_messages`), `:300-336` (`_admitting_assign`, `_worker_visible_messages`), `:379` (in-memory ids use `durable_message_id`); `kernel/scheduler.py:98-109` (`CoordinatorStrategy` docstring: the scheduler grants a worker nothing; the relay is decision-derived) | a TEAM/COORDINATOR worker read nothing (`CoordinatorStrategy.visible_messages`); a DELEGATION delegate read the whole transcript (`DelegationStrategy`), which is what R-06 caught | for topology COORDINATOR a worker's seed = the coordinator message carrying the `assign` that admits it + the committed messages that assign names in `context_refs`, verbatim, in the listed order (+ the task input, appended after the seeds by `collaboration_member.py` as before). Nothing else: no peer return, no earlier coordinator message unless referenced. A ref that does not resolve raises (fail closed; Control already rejected it at the coordinator's commit — `_coordination_fact`, `session_durable_interactions.py:591-603` — so no second validator was added). In-memory message ids now follow Control's durable scheme so refs resolve identically in fresh and resumed runs. Coordinator visibility (all committed messages) and static-recipe visibility unchanged |
| B. Return edge | `control/interaction_state.py:234-242` (`durable_message_id`, the only addition to that file; exported), `control/session_durable_interactions.py:480-504` (`_reply_target`, derived from the recorded decisions: the `assign` at `turn_index - 1` naming this worker → its producer's message id; coordinator / static turns → `None`), `:899` (worker `DurableMessage.in_reply_to` written in the same commit), `:315-338` (`_assert_committed_turn_reusable` now also requires `message.in_reply_to == _reply_target(...)`), `:439-463` (`_assert_coordination_facts` re-binds the consumed target turn of the latest assign — message, outcome, GateResult and return edge — before the coordinator's next admission) | `in_reply_to` was never written (always `None`) | worker messages answer the coordinator message of the assign that admitted them; coordinator messages and static-recipe messages keep `None`; idempotent re-commit and re-admission reproduce the same value; a tampered `in_reply_to` (cleared or pointed elsewhere) is rejected with zero writes at the next admission and at completion. No new durable field: `DurableCoordinationDecision`, `DurableTurn`, `DurableMessage` unchanged (the decision's field set is pinned by test) |
| C. Resume | `orchestration/collaboration_runtime.py:119-207`, `orchestration/collaboration_team.py:77-100` (comment only — the loop already derives the actor from `_next_adaptive_turn`) | `seed_from_durable` reloaded decisions (WP2a); the reachable R-07 premises were not scripted | (a) after the coordinator's `assign(B)` commit with B's turn PENDING/recovered → the resume admits B at `producer+1`, runs it, then the coordinator; (b) after B's commit → the resume admits the coordinator at `producer+2` and reads the committed assign + return; (c) after `conclude` → `next_turn()` is `None` on the first call and the resume commits completion with zero admissions, zero child episodes and zero model effects. `CoordinatorStrategy.next_turn` is never called (counted by monkeypatch: 0). Support fixture extended: `crash_before_admission_at={(actor, turn_index)}` (parent kill at one exact claim) and `crash_before_completion=True` (parent kill between the last child commit and the completion commit) |
| D. D1-a DELEGATION removal | `mas/capability.py:28-41, 61-68` (DELEGATION out of `EXECUTED_MODES` and the pair set; enum value kept), `kernel/scheduler.py:139-147` (`DelegationStrategy` and its dispatch entry deleted), `kernel/__init__.py` (export removed), `mas/contracts.py:11-21` (enum docstring), `:129-135`/`:222-232` (the two DELEGATION-specific validator branches deleted — `CollaborationProtocol` "delegation requires topology=coordinator / coordinator_id" and `TeamSpec` "delegation requires coordinator_id / ≥2 members"; the coordinator-topology clauses that they duplicated remain), `orchestration/builtin_prompts/planner.py:62-65` (hard-coded "delegation requires coordinator topology and coordinator_id" sentence replaced by "coordinator topology requires coordinator_id"; mode/pair lists already derive from the `EXECUTED_*` sets — verified), `tests/contract/public_api_snapshot.json` (`hydramind.kernel.DelegationStrategy` removed; approved export-only change, same as `DebateStrategy` in WP1) | `delegation/coordinator` executed as a second label of the same hub recipe | a DELEGATION team fails closed at `require_executed_team` / workflow admission / session creation with `mode='delegation' is not executed`; no strategy, no dispatch, no prompt advertisement. Every RED/support case and existing test built on `delegation/coordinator` now runs on `team/coordinator` (§2, §4) |
| E. Docs | `docs/architecture/40-orchestration.md:190-200` (§7 executed envelope corrected: DEBATE/DELEGATION declared, not executed), `:239-274` (new §7.1, 36 lines: coordinator-first, one decision fact, assign admits its target / hub-only return, worker visibility, return edge, conclude-driven completion, resume from decisions, budget → FAILED); `docs/architecture/90-decisions.md:288-315` (ADR-0008 addendum, 28 lines: decision fact Agent-produced / Control-recorded; hub-only, no handoff; budget aborts to FAILED as a deliberate divergence from Magentic-One / MAF "force final answer"; stall/replan stays Agent reasoning, no Control ledger) | §7 listed DEBATE/DELEGATION as interpreted strategies; ADR-0008 had no WP2 record | as described; both addenda ≤ 40 lines |

Not touched in WP2b: `orchestration/collaboration_member.py`, `collaboration_interaction.py`, `coordination_projection.py`, `control/interaction_result_binding.py`, `mas/__init__.py`, `harness/`, `gating/`, `planning*`, `agent.py`, `goal_agent.py`, PLAN-002 provider/retry, PLAN-003 profile binding (`git diff ad3b56e --stat` over those paths is empty).

## 2. RED → GREEN (`tests/orchestration/test_plan001_wp0r_red.py`; 32 cases, 0 `xfail` left)

| R-ID | Case | WP2a gate | Now (plain / `--runxfail`) | Closed by | Premise migration / assertion change |
|---|---|---|---|---|---|
| R-06 | `test_r06_delegate_does_not_read_peer_worker_output` | strict xfail | PASS / PASS | A (worker seed = its assign only; A's return not relayed) | label `delegation/coordinator` → `team/coordinator` (D1-a). Original assertion `peer_outputs_seen_by_b == ()` unchanged; **added**: B's seed senders are exactly `((coordinator,),)` and the seed content parses to `assignment(worker_b)` |
| R-07(a) | `test_r07_resume_after_assignment_commit_executes_only_the_assigned_worker` | strict xfail | PASS / PASS | C(a) | **premise migration, assertions preserved**: WP0R killed `worker_a` after `assignment(worker_b)` (the base loop admitted A next; the decision-driven loop never does). The crash now kills the ASSIGNED worker (`worker_b`) inside its admitted episode, which is the durable state the WP0R premise describes ("after the assignment(B) commit"); label → `team/coordinator`. Original assertions `resumed_actors[:1] == (worker_b,)` and `coordinator not in resumed_actors[:1]` unchanged; **added**: durable state at the crash is exactly `(C completed, B pending)` with the single `assign B` fact, and the resumed trajectory is `(B, C)` |
| R-07(b) | `test_r07_resume_after_worker_commit_returns_to_coordinator` | strict xfail | PASS / PASS | B + C(b) | **premise migration, assertions preserved**: WP0R killed `worker_b` after `assignment(worker_a)` (never admitted now). The parent is now killed at the coordinator's SECOND admission (`crash_before_admission_at={(coordinator, 2)}`), i.e. after A's commit — the WP0R premise "after the assigned worker's commit"; label → `team/coordinator`. Original assertion `resumed_actors[:1] == (coordinator,)` unchanged; **added**: first attempt ran `(C, A)` only; durable turns at the crash `(C completed, A completed)`; A's message `in_reply_to` is the coordinator's assign message id; the resumed trajectory is `(C,)` |
| R-06 control | `test_r06_control_hub_workers_see_no_peer_output` | pass | PASS | — | worker seed senders `((),)` → `((coordinator,),)` for A and B (the assign is now visible; still no peer); hub assertion unchanged |
| R-07 control | `test_control_resume_reuses_committed_coordinator_turn_without_replay` | pass | PASS | — | label → `team/coordinator/collect` (the retired label's exact aggregation); assertions unchanged |
| R-03 ×3, R-04, R-08 ×3 | — | pass | PASS | — | label → `team/coordinator`; assertions unchanged |
| R-05 | `test_r05_first_round_conclude_completes_without_worker_effects` | pass | PASS | — | label → `team/coordinator/collect` because its completion half calls `commit_interaction_result` without a typed outcome, which the collect aggregation (what DELEGATION ran) accepts and `coordinator_summary` rejects; assertions unchanged |
| R-02 ×4, R-10 ×2, base control ×2 | parametrised over `HUB_RECIPES` | pass | PASS | — | `HUB_RECIPES = (team/coordinator, team/coordinator/collect)`: the second hub is the same recipe with `collect` aggregation, so the param count (and R-10's `outcome is None` branch) is preserved. R-10 **added**: worker message `in_reply_to` = the assign's message id, coordinator messages `None` |
| R-01, R-09 ×4, R-11 ×5 | — | pass | PASS | — | none |

The `delegation/coordinator` label no longer appears in the module or the support fixture.

## 3. Full three-decision trajectory (`tests/orchestration/test_plan001_wp2b_ownership.py::test_three_decision_trajectory_matches_the_durable_sequence[×2 recipes]`)

Script: coordinator says `assign(A)`, then `assign(B, context_refs=[msg(1, worker_a)])`, then `conclude("both accepted")`; workers say `done-<id>`. Observed over the production entry (interaction id `I` = `interaction-<session>-collaborate`):

| Turn | Actor | Effect order (log) | Seed messages the actor received (sender → content) | Committed message id → `in_reply_to` | Decision fact |
|---|---|---|---|---|---|
| 0 | coordinator | admit(C@0) → child_episode(C@0) → model(C) | — | `msg-I-0-coordinator` → `None` | `(0, assign, worker_a)` |
| 1 | worker_a | admit(A@1) → child_episode(A@1) → model(A) | coordinator → `{"assignment": {"instruction": …, "target": "worker_a"}}` | `msg-I-1-worker_a` → `msg-I-0-coordinator` | — |
| 2 | coordinator | admit(C@2) → child_episode(C@2) → model(C) | coordinator → assign A; worker_a → `done-worker_a` | `msg-I-2-coordinator` → `None` | `(2, assign, worker_b)` |
| 3 | worker_b | admit(B@3) → child_episode(B@3) → model(B) | coordinator → assign B (with `context_refs`); worker_a → `done-worker_a` (relayed by reference, verbatim) | `msg-I-3-worker_b` → `msg-I-2-coordinator` | — |
| 4 | coordinator | admit(C@4) → child_episode(C@4) → model(C) | coordinator, worker_a, coordinator, worker_b (all four) | `msg-I-4-coordinator` → `None` | `(4, conclude, None)` |

Durable after the run: status COMPLETED; turns `(0 C, 1 A, 2 C, 3 B, 4 C)` all COMPLETED; decisions exactly the three facts above, each `producer_outcome_digest == producer.admitted_outcome_digest`; `coordinator_summary` recipe → `outcome.coordinator.summary == "both accepted"`, `collect` recipe → `outcome is None`; session COMPLETED. Companion cases in the same module: an unreferenced peer return is never relayed (B's seed is its assign alone); a ref to an uncommitted message fails the coordinator's commit with zero worker effects and zero writes; resume (a)/(b)/(c) as in §1-C with `CoordinatorStrategy.next_turn` call count 0; the DELEGATION label is rejected before any effect; TEAM/BROADCAST and TEAM/PIPELINE keep their visibility and carry `in_reply_to=None` and no decisions.

## 4. Existing-test modification ledger (WP2b-caused)

| File | Test(s) | Change | Why this is a semantic change, not a weakening |
|---|---|---|---|
| `tests/orchestration/plan001_wp0r_support.py` | fixture | `DELEGATION_COORDINATOR` → `TEAM_COORDINATOR_COLLECT`; `run_attempt(crash_before_admission_at=…, crash_before_completion=…)`; completion spy; `durable_summary` adds `in_reply_to` and `decisions` | D1-a label retirement; the R-07 crash windows must be scriptable; fingerprints gain the two WP2b facts (before/after comparisons still hold) |
| `tests/orchestration/test_plan001_wp0r_red.py` | see §2 | label migration, R-06/R-07 markers removed, additions only | all WP0R assertions preserved |
| `tests/control/test_plan001_coordination_decision.py` | `test_delegation_label_follows_the_same_rules` → `test_collect_hub_follows_the_same_rules_without_a_typed_outcome` (same body on `team/coordinator` + `collect`); new `test_delegation_label_is_rejected_before_any_admission`, `test_worker_message_replies_to_the_assign_that_admitted_it`, `test_replayed_worker_commit_reproduces_the_same_return_edge`, `test_tampered_return_edge_is_rejected_before_the_next_effect[None, msg-elsewhere]`, `test_coordinator_and_static_recipe_messages_reply_to_nothing` (49 → 55) | the rules the delegation case pinned still hold for the collect hub; DELEGATION itself cannot open a session | more is asserted |
| `tests/orchestration/test_collaboration_runtime.py` | `test_coordinator_runtime_follows_recorded_decisions_not_member_order` (worker seeds `()` → exactly the coordinator's assign; the unreferenced peer return is asserted absent); new `test_worker_seed_relays_context_refs_verbatim_in_listed_order`, `test_worker_message_mirrors_the_return_edge_to_its_assign` | WP2a explicitly left worker visibility "unchanged"; WP2b defines it | stronger |
| `tests/orchestration/test_collaboration.py` | `test_coordinator_routes_workers_and_summary_aggregation_reduces` (worker seeds `()` → the assign that admitted each worker); `test_delegation_runs_delegator_first_then_delegates` → `test_delegation_team_fails_closed_before_any_member_runs` (mirrors the DEBATE case) | same | same |
| `tests/kernel/test_kernel_scheduler.py` | `DelegationStrategy` import removed; `test_select_strategy_returns_delegation_for_delegation_protocol` + `test_delegation_recipe_never_takes_its_next_actor_from_the_scheduler` → `test_delegation_is_not_dispatched_and_has_no_strategy`; `test_select_strategy_fails_closed_for_unsupported_combo` second param `DELEGATION/BROADCAST` → `VOTE/COORDINATOR` (the pair clause still needs an unvalidated executed-mode/executed-topology combo); visibility test comment | there is no strategy to select; the pair clause is exercised on a still-unexecuted pairing | fail-closed asserted where dispatch was |
| `tests/mas/test_capability.py` | `test_executed_envelope_equals_full_enums_except_debate` → `…_and_delegation`; DELEGATION param of `test_all_executed_per_axis_values_pass` → `TEAM/COORDINATOR`; new `test_delegation_is_rejected_as_an_unexecuted_mode[×2]`; unsupported-pair param → `VOTE/COORDINATOR`; matrix assertion drops the DELEGATION pair | D1-a | rejection asserted where acceptance was |
| `tests/mas/test_contracts.py` | `test_delegation_requires_coordinator_topology_and_identity` → `test_delegation_stays_declared_but_carries_no_protocol_rule` | the DELEGATION-only validator branches are gone; the coordinator-topology clause they duplicated is asserted instead | — |
| `tests/orchestration/test_planner_prompt_envelope.py` | `…_and_not_debate` → `…_or_delegation` (advertised modes are exactly `{team, vote}`; "delegation" absent from the prompt); "delegation requires coordinator topology" → "coordinator topology requires coordinator_id" | prompt must not advertise a retired mode | — |
| `tests/contract/public_api_snapshot.json` | `hydramind.kernel.DelegationStrategy` removed | approved export-only change | — |
| unmodified & passing | `tests/control/test_durable_interaction.py`, `tests/contract/test_plan002_outcome_truth.py`, `tests/orchestration/test_native_team_e2e.py`, `tests/orchestration/test_interaction_resume.py`, `tests/orchestration/test_s4_owner_boundary_red.py`, `tests/contract/test_architecture_invariants.py`, `tests/contract/test_event_detail_schema.py` | — | — |

## 5. Whitelist compliance

| File | Status |
|---|---|
| `orchestration/collaboration_runtime.py`, `collaboration_team.py` (comments), `control/session_durable_interactions.py`, `kernel/scheduler.py`, `kernel/__init__.py` (export), `mas/capability.py`, `mas/contracts.py`, `orchestration/builtin_prompts/planner.py` | whitelist |
| `control/interaction_state.py` | whitelist, helpers only: `durable_message_id` + module docstring; NO new fields |
| `control/interaction_result_binding.py`, `orchestration/collaboration_member.py`, `collaboration_interaction.py`, `coordination_projection.py`, `mas/__init__.py` | not needed, untouched |
| `harness/`, `gating/`, `planning*`, `agent.py`, `goal_agent.py`, PLAN-002 provider/retry, PLAN-003 binding | untouched |

No FSM, registry, ledger, routing DSL, handoff, Debate, peer messaging. No new durable field (`in_reply_to` already existed). Control still never generates a decision.

## 6. Commands, exit codes, counts (2026-09-11, worktree interpreter)

| # | Command (prefix `cd <worktree> && PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python`) | Result | exit |
|---|---|---|---|
| a1 | `-m pytest tests/orchestration/test_plan001_wp0r_red.py -q -p no:cacheprovider -rxX` | `32 passed` (0 xfailed, 0 xpassed) | 0 |
| a2 | same `--runxfail` | `32 passed` | 0 |
| b1 | `-m pytest tests/control/test_plan001_coordination_decision.py -q -p no:cacheprovider` | `55 passed` (49 → 55) | 0 |
| b2 | `-m pytest tests/orchestration/test_plan001_wp2b_ownership.py -q -p no:cacheprovider` | `10 passed` (new) | 0 |
| c | `-m pytest tests/control tests/kernel tests/mas tests/orchestration tests/contract -q -p no:cacheprovider -rxXf` | `1158 passed` | 0 |
| d | `-m pytest tests -q -p no:cacheprovider -rxX` | `1545 passed in 73.15s`, 0 xfailed, 0 failed, 0 xpassed | 0 |
| e1 | `<main>/.venv/bin/python -m ruff check src tests --no-cache` | `All checks passed!` | 0 |
| e2 | `PYTHONPATH=$PWD/src <main>/.venv/bin/python -m mypy --strict src` | `Success: no issues found in 150 source files` | 0 |
| f | `git diff --stat -- src`; `git status --porcelain` | §8 | 0 |

## 7. Full-suite delta vs the WP2a gate baseline (1523 passed / 3 xfailed / 0 failed)

- Now: 1545 passed / 0 xfailed / 0 failed / 0 xpassed. Delta: +22 passed, −3 xfailed.
- −3 xfailed → passed (RED→GREEN, §2): R-06 (1), R-07(a) (1), R-07(b) (1): +3.
- +10: new `tests/orchestration/test_plan001_wp2b_ownership.py` (trajectory ×2, unreferenced peer, uncommitted ref, resume a/b/c, delegation rejection, static ×2).
- +6: `tests/control/test_plan001_coordination_decision.py` 49 → 55 (§4).
- +2: `tests/orchestration/test_collaboration_runtime.py` (two new cases).
- +2: `tests/mas/test_capability.py` (`test_delegation_is_rejected_as_an_unexecuted_mode` ×2).
- −1: `tests/kernel/test_kernel_scheduler.py` (two delegation ids → one).
- 0: replaced 1→1 ids in `test_collaboration.py`, `test_contracts.py`, `test_planner_prompt_envelope.py`, `test_plan001_coordination_decision.py` (delegation label → collect hub).
- 3 + 10 + 6 + 2 + 2 − 1 = 22. No other id changed status.

## 8. Diff stat and status

`git diff --stat -- src` (whole worktree = WP0R + WP1 + WP2a + WP2b; WP2b-only deltas in brackets, vs the WP2a evidence §9):

```
 src/hydramind/control/control_plane.py             |  10 +-
 .../control/interaction_result_binding.py          |  90 ++++-
 src/hydramind/control/interaction_state.py         | 212 +++++++++++   [197 → 212]
 .../control/session_durable_interactions.py        | 421 ++++++++++++++++++++-   [346 → 421]
 src/hydramind/control/session_service.py           |  10 +-
 src/hydramind/kernel/__init__.py                   |   4 -   [2 → 4]
 src/hydramind/kernel/scheduler.py                  | 137 ++-----   [117 → 137]
 src/hydramind/mas/capability.py                    |  12 +-   [6 → 12]
 src/hydramind/mas/contracts.py                     |  45 +--   [20 → 45]
 src/hydramind/mas/protocol_outcomes.py             |  48 +--
 src/hydramind/orchestration/agent_execution.py     |  12 +-
 .../orchestration/builtin_prompts/planner.py       |   7 +-   [5 → 7]
 .../orchestration/collaboration_interaction.py     |  70 ++--
 .../orchestration/collaboration_member.py          |   3 +
 .../orchestration/collaboration_runtime.py         | 240 +++++++++++-   [149 → 240]
 src/hydramind/orchestration/collaboration_team.py  |  77 ++--   [71 → 77]
 src/hydramind/orchestration/planning_payloads.py   |  52 ++-
 17 files changed, 1158 insertions(+), 292 deletions(-)
```

Untracked src: `src/hydramind/orchestration/coordination_projection.py` (WP2a, unchanged). `git diff --stat -- tests docs`: 21 files, +694/−361 (WP1 + WP2a + WP2b). Untracked tests: `tests/control/test_plan001_coordination_decision.py`, `tests/orchestration/plan001_wp0r_support.py`, `tests/orchestration/test_plan001_wp0r_red.py`, `tests/orchestration/test_plan001_wp1_planner_ingestion.py`, **`tests/orchestration/test_plan001_wp2b_ownership.py` (new, 337 lines)**. `git status --porcelain`: 17 `M` under `src/`, 19 `M` under `tests/`, 2 `M` under `docs/architecture/`, `??` for the untracked files above plus `docs/checkpoints/PLAN-20260809-001/`. Nothing staged; no commits; no push.

## 9. Contract negative cases (§7) — checked

- Projection never falls back; a worker seed never contains an unrelayed peer output (R-06; `_worker_visible_messages` raises rather than substituting).
- `in_reply_to` never points to anything but the worker's own assign (`_reply_target` is derived from the decision at `turn_index − 1`; tamper → rejected before the next effect).
- Static recipes: no decision, all-members completion, visibility unchanged, `in_reply_to=None`.
- Resume calls no `SchedulingStrategy.next_turn` (counted: 0); the kernel's adaptive `next_turn` still raises `AdaptiveRecipeError`.
- Safety budget: no round/turn cap exists in the loop today (grep over `orchestration/collaboration_*.py`: none); the rule "exhaustion → FAILED, never a fabricated conclude" is recorded in §7.1 and the ADR-0008 addendum. No cap was added (out of scope).
- PLAN-002 recomputation / repair / retry, PLAN-003 binding, `harness/`, `gating/`: untouched.
- No Debate, handoff, escalate, peer messaging, judge/human arbitration; no stall/replan ledger in Control.
- No commit / push / new worktree.

## 10. Deviations and open items for the gate

1. **Admission now re-binds the consumed worker return** (`_assert_coordination_facts`, `session_durable_interactions.py:439-463`): the coordinator's next admission depends on the target's COMPLETED turn, so that turn's message, outcome, GateResult and `in_reply_to` are re-checked before any effect. Small extension of the WP2a R-08 rule in a whitelisted file; without it a tampered return edge was caught only at completion.
2. **Second hub label.** Rather than dropping the `delegation/coordinator` params (which would shrink the RED module to 28), `HUB_RECIPES` keeps two recipes: `team/coordinator` (`coordinator_summary`) and `team/coordinator/collect` (`collect`, the retired label's exact aggregation). R-05 and the R-07 control moved to the collect hub because their assertions call the plain completion commit. The module stays 32/32.
3. **`context_refs` usability.** The harness `Message` (`harness/base.py`, off-limits) carries no id, so a Coordinator Agent can only name refs through the deterministic scheme `msg-<interaction_id>-<turn_index>-<sender>`; the mechanism is complete and gated, the prompt/surface that tells the coordinator those ids is a follow-up outside WP2b's whitelist.
4. **Kernel visibility rule.** `CoordinatorStrategy.visible_messages` still grants a worker nothing; the relay is derived from the recorded decision in the orchestration runtime (the kernel `Interaction` carries no decisions). Documented in the strategy docstring and the kernel test.
5. **DELEGATION validator branches deleted** per the WP2b instruction; the enum value stays (rejected by capability at projection, workflow admission, session creation and executor).
