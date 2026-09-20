# CHK-P001-WP2A-FACT — Evidence (executor)

- Plan: `PLAN-20260809-001`
- Slice: WP2a — Control-owned coordination fact + rules + typed projection + decision-driven loop (contract `dev-notes/plans/PLAN-20260809-001-WP2-contract.md`, accepted 2026-09-10, D1-a, authority-notice re-partition)
- Base SHA: `ad3b56e` (`docs(checkpoint): record PLAN-002 execution truth gates`)
- Worktree / branch: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` / `codex/plan-20260809-001-wp0r` (uncommitted WP0R + WP1 + WP2a; nothing staged, committed or pushed)
- Interpreter: `PYTHONPATH=<worktree>/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python` (`hydramind.__file__` verified as `<worktree>/src/hydramind/__init__.py`)
- Prerequisite gates: `CHK-P001-WP0R-RED` (pass), `CHK-P001-WP1-BOUNDARY` (pass; full-suite baseline 1458 passed / 16 xfailed / 0 failed)
- Owned R-IDs (re-partition): R-01, R-02, R-03, R-05, R-08. R-04 turned green as a by-product of the loop (its assertions are unchanged). R-06, R-07 are WP2b.
- Date: 2026-09-11

## 0. The single coordination fact

### 0.1 Canonical decision content (what the Coordinator Agent's committed message must be)

Exactly one top-level key; anything else parses to `None` and is rejected by Control with zero writes (no default target, no member-order fallback, no "closest" member).

```json
{"assignment": {"target": "<member id>", "instruction": "<text>",
                "expected_output": "<text>"?, "context_refs": ["<msg id>", ...]?}}
{"conclude": {"summary": "<text>"}}
```

- `target`, `instruction`: required non-empty strings; `expected_output`: optional non-empty string; `context_refs`: optional list of distinct non-empty message ids that must name COMPLETED messages of this interaction; `summary`: required string.
- The parser input is `child_result_content(outcome)` — the SAME content Control commits as the coordinator's `DurableMessage` (the compact re-serialisation `default_report_builder` yields for JSON output). Orchestration parses it before the commit; Control re-parses it inside the commit.
- Parser: `src/hydramind/control/interaction_state.py:285` `parse_coordination_decision` (pure; shape comment at `:232-241`). Typed results `CoordinationAssignment` (`:252`) / `CoordinationConclusion` (`:266`), union `CoordinationDecision` (`:276`).

### 0.2 Digest rule

`coordination_decision_digest` (`interaction_state.py:353`) = sha256 over `json.dumps(canonical_coordination_decision(d), ensure_ascii=False, separators=(",", ":"), sort_keys=True)` where the canonical form (`:339`) is `{"kind":"assign","target","instruction","expected_output","context_refs":[...]}` or `{"kind":"conclude","summary"}`. Shared by Orchestration and Control; `test_digest_covers_the_whole_parsed_decision` proves every field participates.

### 0.3 The durable fact

`DurableCoordinationDecision` (`interaction_state.py:131`, frozen): `id` (= `decision-<interaction_id>-<producer_turn_index>`, `:224`), `interaction_id`, `producer_turn_index`, `producer_agent_id`, `producer_outcome_digest` (== producer turn's `admitted_outcome_digest`), `kind: assign|conclude`, `target_agent_id` (member for assign, `None` for conclude), `decision_digest`, `recorded_at`. Stored only in `DurableInteraction.decisions` (`:181`); `latest_decision()` at `:200`. This is the only new durable field/type. `DurableTurn` / `DurableMessage` unchanged. Consumption of an assign is never stored: it is derived from the target's COMPLETED turn at `producer_turn_index + 1`.

## 1. Areas A–F (files / lines, before → after)

| Area | File:lines | Before (`ad3b56e`) | After (WP2a) |
|---|---|---|---|
| A. Fact + parser + digest | `control/interaction_state.py:131-149, 181, 200-203, 224-364` | no decision type; nothing in `DurableInteraction` records what the coordinator decided | §0 above; `__all__` extended |
| B. Atomic write | `control/session_durable_interactions.py:721-858` (`commit_durable_child_execution`, `decision=` kwarg `:730`), `_coordination_fact` `:482-554`; pass-through `control/session_service.py:1439,1487`, `control/control_plane.py:564,610` | commit wrote turn + message + outcome only | on the coordinator turn of an adaptive interaction Control re-parses the committed content, requires it to equal the supplied decision, rejects missing/malformed/self-target/non-member/unknown `context_refs`/already-concluded/duplicate-producer with `DurableInteractionConflictError` and ZERO writes; otherwise appends the fact to `decisions` in the same `_bumped` write as the turn (`:837-849`). A worker turn (or a static recipe) carrying a decision is rejected (`:750`). Idempotent replay of a committed coordinator turn also re-checks the recorded `decision_digest`. `_child_result_content` is now public `child_result_content` (`:861`) so both sides parse the same bytes |
| C. Admission | `session_durable_interactions.py:557-628` (`admit_durable_child_execution` hook `:614-625`), `_assert_coordination_facts` `:366-426`, `_assign_consumed` `:429-440`, `_assert_adaptive_actor_admissible` `:443-479`; `control/interaction_result_binding.py:23-70` (`admitted_team_spec`, `is_adaptive_coordinator_interaction`, `adaptive_coordinator_id`) | any declared member could be admitted at any turn; binding covered actor/attempt/parent/harness/trace/request digest only | for topology COORDINATOR (TEAM and DELEGATION labels), before any effect: every stored fact is re-bound to its producer (interaction id, decision id, monotone producer index, producer is a COMPLETED coordinator turn with matching `admitted_outcome_digest`, reusable committed turn, re-parse of the committed message reproduces kind/target/digest) — then the recorded decisions are the ONLY admission source: no decision → coordinator only; `conclude` → nobody; unconsumed `assign` → its target at `producer+1` only; consumed `assign` → coordinator at `producer+2` only. Re-admission of an already COMPLETED turn stays on the existing reuse path |
| D. Completion | `session_durable_interactions.py:917-1000` (adaptive branch `:960-989`); `interaction_result_binding.py:124-159` | completion required one COMPLETED turn per declared member, `{agent_ids} == member_ids`; `COORDINATOR_SUMMARY` source = "the one coordinator message" content | static recipes keep the all-members rule verbatim; adaptive recipes complete only when turns are contiguous, all actors are members, every fact re-binds, and `latest_decision()` is a `conclude` produced by the LAST committed turn. `CoordinatorOutcome.summary` is recomputed from the conclude's parsed `summary` on the coordinator message the latest decision names (PLAN-002 recomputation pattern unchanged; the requested outcome is still compared, never trusted) |
| E. Typed projection (Orchestration seam) | `orchestration/coordination_projection.py` (new, 70 lines): `project_coordination_decision`, `project_coordination_decision_from_outcome`, `coordinator_conclusion_summary`, `DecisionProjection`; `orchestration/agent_execution.py:181,259-261`; `orchestration/collaboration_member.py:52,89`; `orchestration/collaboration_interaction.py:184-199` (`coordinator_summary_outcome`) | no projection; `aggregate_results`/`team_typed_outcome` took the coordinator's first result content as the summary, defaulting to `""` | the loop hands `invoke_child_episode` a projection only for coordinator turns; its result rides unchanged into `consume_child_execution_outcome(decision=...)`. Orchestration reads nothing but the content (no member order, turn count, protocol, history). The wire/typed `coordinator_summary` is the LAST coordinator result parsed as a conclude; a coordinator that never concluded raises instead of defaulting |
| F. Decision-driven loop | `orchestration/collaboration_runtime.py:48-55` (`RecordedDecision`), `:161-171` (`seed_from_durable` reloads facts of COMPLETED producers), `:194-227` (`next_turn`), `:229-251` (`_next_adaptive_turn`), `:253-260` (`_assign_consumed`), `:270-289` (mirror on `record_member_message`); `orchestration/collaboration_team.py:77-92, 156-163`; `kernel/scheduler.py:86-96, 109, 146` | `NativeTeamInteractionRuntime.next_turn` asked `SchedulingStrategy.next_turn`; `CoordinatorStrategy` = workers first in declared order then coordinator; `DelegationStrategy` = delegator then every delegate in declared order | for topology COORDINATOR the next actor is derived from the latest recorded decision exactly as Control admits (no decision → coordinator; unconsumed assign → target; consumed assign → coordinator; conclude → stop). The scheduler's `next_turn` for both adaptive strategies raises `AdaptiveRecipeError` (fail closed) so no code path can fall back to member order; `visible_messages` is untouched (WP2b). The coordinator reads every committed message; worker visibility is unchanged (WP2b). A coordinator turn without an admissible decision is rejected by Control and fails the interaction; the in-memory mirror raises the same way |

Not touched: `harness/`, `gating/`, `planning*`, PLAN-003 profile binding, PLAN-002 provider/retry code, any resume-from-decisions rewrite beyond reloading the facts, `in_reply_to`, visibility filtering, DELEGATION removal.

## 2. RED → GREEN (`tests/orchestration/test_plan001_wp0r_red.py`)

| R-ID | Case | WP1 gate | Now (plain / `--runxfail`) | Closed by | Assertion change |
|---|---|---|---|---|---|
| R-01 | `test_r01_first_child_effect_is_the_coordinator` | xfail | PASS / PASS | C + F (no decision → only the coordinator is admissible/scheduled) | none |
| R-02 ×4 | `test_r02_assignment_target_selects_the_only_worker[{team,delegation}/coordinator-{worker_a,worker_b}]` | xfail ×4 | PASS ×4 | B + C + F (the recorded assign admits exactly its target) | none |
| R-03 ×3 | `test_r03_missing_or_invalid_decision_yields_zero_worker_effects[empty,malformed,unknown_member]` | xfail ×3 | PASS ×3 | B (coordinator commit rejected, zero writes; 1 pending turn, no worker) | none |
| R-04 | `test_r04_subset_selection_returns_to_coordinator` | xfail | PASS | F (consumed assign returns to the coordinator; B never runs) | none (visibility half is satisfied because only the coordinator ever reads A's return on this trajectory; WP2b owns relay rules) |
| R-05 | `test_r05_first_round_conclude_completes_without_worker_effects` | xfail | PASS | D + F | **premise migration, assertions preserved** (§2.1) |
| R-08 ×3 | `test_r08_invalid_durable_coordination_fact_fails_closed_before_worker_effect[unknown_member,cross_interaction,producer_outcome_mismatch]` | xfail ×3 | PASS ×3 | B (unknown_member), C (cross_interaction, producer_outcome_mismatch: rejected at the resumed worker admission before any effect) | `unknown_member`: **premise migration, assertions preserved** (§2.2); the other two: none |
| R-10 ×2 (S4 sentinel) | `test_r10_every_child_effect_is_admitted_gated_and_committed[…]` | pass ×2 | PASS ×2 | — | script moved to the coordinator-first trajectory `C(assign A) -> A -> C(conclude)`; every S4 assertion (admission→child harness→gate→commit per effect, leases cleared, digests) unchanged; adds the decisions/producer-digest binding and the conclude-summary check |
| Base control ×2 | `test_control_base_trajectory_follows_the_coordinator_decisions[…]` (was `…follows_declared_member_order`) | pass ×2 | PASS ×2 | — | the WP0R control pinned the strategy-fixed trajectories the RED cases correct (`(A,B,C)` / `(C,A,B)`); it now pins `assignment(B) -> B -> conclude` under both labels and the recorded decisions |
| R-06 control | `test_r06_control_hub_workers_see_no_peer_output` | pass | PASS | — | coordinator scripts `assign A, assign B, conclude`; same isolation assertions plus the hub reading both returns |
| R-07 control | `test_control_resume_reuses_committed_coordinator_turn_without_replay` | pass | PASS | — | the killed worker is the ASSIGNED one (`worker_b`), since nothing else is admitted; resume runs `(worker_b, coordinator)`; committed coordinator turn reused (`recovered_from_turn_index == 1`); adds the decisions check |
| R-09, R-11 | unchanged (WP1) | pass | PASS | — | none |

### 2.1 R-05 premise migration (this pass)

- Before: completion half opened a second hub, ran `conclude()` with `crash_actors={WORKER_A}`, asserted `killed.error is not None`, then called `commit_interaction_result`. Under the decision-driven loop nobody is admitted after a conclude, so the kill never fires and the premise assertion itself failed.
- After: the same run (`run_fresh_hub(DELEGATION, script=[conclude()])`) is observed; `commit_interaction_result` (the exact Control commit the executor calls) is invoked again on that interaction.
- Preserved assertions: `worker_effects == ()`; `completion_error is None and after["status"] == "completed"`. Added (per ruling): the durable turns are exactly `(coordinator,)` and the replay leaves the aggregate byte-identical (`after == before`).

### 2.2 R-08[unknown_member] premise migration (this pass)

- Before: `assignment("worker_z")` with `crash_before_admission={WORKER_A}` (parent killed while admitting worker_a) then a resume; asserted `first.error is not None`. After WP2a no worker admission follows an invalid decision, so the crash window does not exist.
- After: one attempt with `assignment("worker_z")`; the coordinator's own commit is the rejection point.
- Preserved assertion: `worker_effects == ()` (with the same facts payload). Added (per ruling): `first.decision.kind == "fail"` with error containing `not a declared member`; `interaction.decisions == ()`; `messages == ()`; the only durable turn is the coordinator's admitted, uncommitted claim `(0, coordinator, pending)`.
- The `cross_interaction` and `producer_outcome_mismatch` params keep the WP0R crash-then-resume premise unchanged (it is reachable: the parent is killed before the ASSIGNED worker's admission).

### 2.3 Resolution of the WP1-gate `xpassed`

`test_r06_delegate_does_not_read_peer_worker_output` had been left `xfail(strict=False)` by the earlier WP2a pass because its WP0R fixture (`assignment(B)` only) became vacuous once the loop was `C -> B`: no peer output existed to leak, so the isolation assertion passed without proving anything. This pass re-armed it `strict=True` on `C(assign A) -> A -> C(assign B) -> B -> C(conclude)` (assertion unchanged: worker_b's seed carries no worker sender). Under `--runxfail` it now fails with `assert ('worker_a',) == ()` because `DelegationStrategy.visible_messages` still hands a delegate the accumulated transcript — the genuine WP2b visibility RED.

## 3. Still RED (strict xfail; all fail under `--runxfail`)

| R-ID | Case | Owner | Reason (as in the marker) |
|---|---|---|---|
| R-06 | `test_r06_delegate_does_not_read_peer_worker_output` | WP2b visibility / relay-by-reference | `DelegationStrategy.visible_messages` hands worker_b the transcript including worker_a's return (§2.3) |
| R-07(a) | `test_r07_resume_after_assignment_commit_executes_only_the_assigned_worker` | WP2b resume RED + D1-a premise migration | fixture kills `worker_a` after `assignment(worker_b)`; the loop never admits it, so `first.error is not None` fails. The semantic on the reachable premise (kill the ASSIGNED worker; resume runs exactly it; no coordinator replay) is already pinned green by `test_control_resume_reuses_committed_coordinator_turn_without_replay` — WP2b should migrate R-07(a) onto that premise (and onto TEAM/COORDINATOR under D1-a) rather than treat it as an open semantic |
| R-07(b) | `test_r07_resume_after_worker_commit_returns_to_coordinator` | WP2b return edge + resume premise | `DurableMessage.in_reply_to` is never written; fixture kills `worker_b` after `assignment(worker_a)` (never admitted). A crash AFTER the assigned worker's commit needs a parent kill at the coordinator's second admission, which `plan001_wp0r_support.run_attempt` cannot yet script |

`xfail` count in the module: 16 (WP0R/WP1) → 3.

## 4. Control-level tests (new: `tests/control/test_plan001_coordination_decision.py`, 49 cases, all pass)

- Projection: `test_projection_parses_only_the_canonical_shape` ×17 (canonical assign/conclude with and without optionals, whitespace; empty, prose, missing target/instruction, empty target, extra key, non-list refs, duplicate refs, two top-level keys, non-string summary, empty conclude, unknown key, non-object); `test_digest_covers_the_whole_parsed_decision`.
- Atomic write: `test_coordinator_turn_and_decision_are_one_write` (version +1, fact fields, producer digest binding); `test_store_failure_leaves_neither_turn_nor_decision` (store `put` raises once: no half state; the same commit then succeeds); `test_invalid_or_mismatched_decision_is_rejected_with_zero_writes` ×10 (decision omitted, empty content, malformed content with decision, target/instruction/kind recompute mismatch, unknown member, self-target, missing instruction, context_ref not committed) — session snapshot byte-identical; `test_context_refs_must_name_committed_messages_of_this_interaction`.
- Admission: `test_worker_admission_without_decision_is_rejected_before_any_effect` ×2; `test_worker_turn_can_never_carry_a_decision`; `test_assign_consumption_is_derived_from_the_target_turn_never_stored` (no `consumed` attribute; unconsumed admits only target@p+1; consumed admits only coordinator@p+2; facts unchanged); `test_tampered_stored_fact_is_rejected_before_the_worker_is_admitted` ×5 (foreign interaction, producer digest, decision digest, non-member target, producer agent); `test_tampered_producer_message_is_rejected_before_the_worker_is_admitted`.
- Completion: `test_conclude_completes_and_admits_nobody` (invented summary rejected; two of three members acted; replay exact); `test_first_round_conclude_completes_with_only_the_coordinator_acted`; `test_delegation_label_follows_the_same_rules`; `test_completion_requires_a_conclude_from_the_last_turn` ×2; `test_completion_rechecks_every_stored_fact`; `test_static_recipe_keeps_all_members_rule_and_carries_no_decision`; `test_decisions_round_trip_sqlite_and_replay_exactly`.

## 5. Existing-test modification ledger (WP2a-caused; WP1's are ledgered in `CHK-P001-WP1-BOUNDARY-evidence.md` §5 and are not repeated)

| File | Test(s) | Change | Why this is a semantic change, not a weakening |
|---|---|---|---|
| `tests/kernel/test_kernel_scheduler.py` | `test_coordinator_schedules_workers_first_then_coordinator_last` → `test_coordinator_recipe_never_takes_its_next_actor_from_the_scheduler[×3]`; `test_delegation_schedules_delegator_first_then_delegates` → `test_delegation_recipe_never_takes_its_next_actor_from_the_scheduler`; `test_coordinator_sees_all_peers_but_workers_are_independent` fixture (lead→writer turns, explicit `Turn`s) | the deleted tests pinned "workers first in declared order, coordinator last" / "delegator then every delegate in declared order" — exactly the root cause WP0R proved (R-01/R-02). After WP2a a scheduler that picks an actor for an adaptive recipe is a contract violation (owner matrix: Kernel must not select actors), so the replacement asserts `AdaptiveRecipeError` on empty/partial/complete turn sets. Visibility assertions (coordinator reads all, worker reads none / delegate reads the accumulated messages) are kept verbatim | fail-closed is asserted where a decision source used to be asserted; nothing about visibility or the static recipes changed |
| `tests/orchestration/test_collaboration_runtime.py` | `test_coordinator_runtime_marks_handoff_and_threads_worker_outputs` → `test_coordinator_runtime_follows_recorded_decisions_not_member_order`; new `test_coordinator_runtime_fails_closed_without_a_decision` | the old test pinned `writer, reviewer, lead` from member order and the coordinator reading both outputs at the end; the new one pins `lead(assign reviewer) → reviewer → lead(assign writer) → writer → lead(conclude)` with the handoff flag, `turn_detail`, per-turn seeds (coordinator reads every committed message; worker reads nothing) and the recorded decisions; the second test pins that a coordinator without a decision records nothing and stays the next actor | more is asserted (per-episode seeds, decisions, fail-closed), nothing less |
| `tests/orchestration/test_collaboration.py` | `test_coordinator_topology_emits_handoff_to_coordinator`; `test_coordinator_routes_workers_and_summary_aggregation_reduces`; `test_delegation_runs_delegator_first_then_delegates`; helper `_SeedRecordingHarness` gains `script` / `seeds_by_role`; helper `_parsed` | the coordinator must now speak the canonical decision shape (free text is rejected by Control, R-03), so fixtures script `assign`/`conclude`; handoffs are per coordinator turn (2); results order follows decisions (`lead, reviewer, lead, writer, lead` — declared order deliberately NOT followed); worker independence still asserted (`seed == ()`); the coordinator's seeds are asserted per episode; `coordinator_summary` is the conclude's summary; the delegate's seed (delegator instruction only) and the return-to-delegator edge are asserted; `collect` aggregation asserted | the trajectory under test changed by contract; every former isolation/aggregation assertion survives in a stronger form |
| `tests/control/test_durable_interaction.py` | `test_coordinator_outcome_recorded_typed_and_durable`; helper `_ContentHarness` accepts a per-role list | lead scripts `assignment("helper")` then `conclude("final summary by lead")`; asserts the same `summary == "final summary by lead"` plus turns `[lead, helper, lead]` and the two decisions | the summary source is now the conclude (contract §2 WP2a); a coordinator emitting free text cannot be committed |
| `tests/contract/test_plan002_outcome_truth.py` | `gated_team` fixture (coordinator mode: `lead(assign writer) → writer → lead(conclude)`, decision passed on lead turns, roles by actor); `test_bound_aggregate_round_trips_sqlite_and_replay_is_exact` (3 turns / 2 decisions for coordinator mode); `test_damaged_source_is_rejected_before_first_and_replay_write` (duplicate-turn index generalised); `test_sqlite_reopen_rejects_damaged_completed_source_without_write` (keeps messages beyond index 1); `test_real_team_episode_sqlite_restart_does_not_reinvoke_agents` (scripted contents = coordinator contents, invocation count = len(script)) | under the adaptive admission rule a workers-first fixture cannot be admitted, so the PLAN-002 gated fixture takes the only admissible trajectory; the PLAN-002 truths (forged/mismatched outcome rejected, recomputation from durable content, replay exactness, damage rejected before first and replay write, no re-invocation on restart) are asserted unchanged; vote and subagent modes untouched | the assertions are PLAN-002's; only the admissible coordinator trajectory and the summary source moved |
| `tests/contract/public_api_snapshot.json`, `tests/contract/test_public_api_snapshot.py`, `tests/contract/test_event_detail_schema.py`, `tests/contract/test_architecture_invariants.py`, `tests/orchestration/test_native_team_e2e.py`, `tests/orchestration/test_interaction_resume.py`, `tests/orchestration/test_s4_owner_boundary_red.py` | — | not modified by WP2a (the snapshot's only diff is WP1's `DebateStrategy` removal); all pass. `AdaptiveRecipeError` is deliberately not exported from `hydramind.kernel` | — |
| `tests/orchestration/test_plan001_wp0r_red.py` (untracked; WP0R-authored) | see §2 / §3 | positive controls and R-10 moved to the coordinator-first trajectory (earlier WP2a pass); this pass: R-05 and R-08[unknown_member] premise migrations, R-06 re-armed strict on a non-vacuous fixture, R-07 reasons made accurate, module docstring updated | all RED assertions preserved; additions only |

## 6. Whitelist and amendments

Contract §5 WP2a whitelist: `control/interaction_state.py`, `control/session_durable_interactions.py`, `control/interaction_result_binding.py`, plus minimal orchestration pass-through. Re-partition (authority notice) adds the typed projection and the decision-driven loop to WP2a.

| File | Status |
|---|---|
| `control/interaction_state.py`, `control/session_durable_interactions.py`, `control/interaction_result_binding.py` | whitelist |
| `control/control_plane.py`, `control/session_service.py`, `orchestration/agent_execution.py` | `decision` kwarg pass-through only (no logic) |
| `orchestration/collaboration_member.py` (+3 lines) | **approved amendment 1**: `decision_projection` kwarg pass-through, zero logic |
| `orchestration/coordination_projection.py` (new) + parser/digest living in `control/interaction_state.py` | **approved amendment 2**: the pure parser and digest sit beside the fact so Control re-runs the SAME function; Orchestration keeps the seam module. Control is the validator, not the decision source (it never invents a decision; it only refuses one that does not reproduce from the committed bytes) |
| `orchestration/collaboration_team.py`, `orchestration/collaboration_runtime.py` | decision-driven loop (re-partition WP2a) |
| `orchestration/collaboration_interaction.py` (`coordinator_summary_outcome`) | required by contract §2 WP2a: `CoordinatorOutcome.summary` source = the conclude; the wire payload and Control's recomputation now agree |
| `kernel/scheduler.py` (`AdaptiveRecipeError`, adaptive `next_turn` fail closed, `visible_messages` untouched) | the contract lists "Kernel no longer owns next-actor logic" under WP2b; it was pulled forward with the loop so that no path can fall back to member order once the loop stopped calling the strategy (contract §7 negative case). Flagged here as a deviation for the gate to accept or push back; reverting it would leave a dead but callable decision source |
| `kernel/__init__.py`, `mas/*`, `orchestration/builtin_prompts/planner.py`, `orchestration/planning_payloads.py`, the WP1 parts of `collaboration_interaction.py` / `collaboration_team.py` / `scheduler.py` | WP1 (already gated) |

Not touched: `harness/`, `gating/`, `planning.py`/`planning_invocation.py`, PLAN-003 profile binding, PLAN-002 provider/retry. No FSM, registry, ledger, routing DSL, second durable aggregate. No new fields on `DurableTurn`/`DurableMessage`. WP2b items not implemented (visibility filtering, resume-from-decisions rewrite, `in_reply_to`, DELEGATION removal).

## 7. Commands, exit codes, counts (2026-09-11, worktree interpreter)

| # | Command (prefix `cd <worktree> && PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python`) | Result | exit |
|---|---|---|---|
| a1 | `-m pytest tests/orchestration/test_plan001_wp0r_red.py -q -p no:cacheprovider -rxX` | `29 passed, 3 xfailed` (xfail: R-06, R-07(a), R-07(b); 0 xpassed) | 0 |
| a2 | same `--runxfail` | `3 failed, 29 passed` — failed ids exactly R-06, R-07(a), R-07(b) | 1 (expected) |
| b | `-m pytest tests/control/test_plan001_coordination_decision.py -q -p no:cacheprovider` | `49 passed` | 0 |
| c | `-m pytest tests/control tests/kernel tests/mas tests/orchestration/test_collaboration.py tests/orchestration/test_collaboration_runtime.py tests/orchestration/test_interaction_resume.py tests/orchestration/test_s4_owner_boundary_red.py tests/orchestration/test_native_team_e2e.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_protocol_outcomes.py tests/contract/test_public_api_snapshot.py tests/contract/test_architecture_invariants.py tests/contract/test_event_detail_schema.py tests/orchestration/test_plan001_wp1_planner_ingestion.py -q -p no:cacheprovider -rxX` | `546 passed` | 0 |
| d | `-m pytest tests -q -p no:cacheprovider -rxX` | `1523 passed, 3 xfailed in 88.39s`, 0 failed, 0 xpassed | 0 |
| e1 | `<main>/.venv/bin/python -m ruff check src tests --no-cache` | `All checks passed!` | 0 |
| e2 | `PYTHONPATH=$PWD/src <main>/.venv/bin/python -m mypy --strict src` | `Success: no issues found in 150 source files` | 0 |
| f | `git diff --stat -- src`; `git status --porcelain` | §9 | 0 |

## 8. Full-suite delta vs the WP1 gate baseline (1458 passed / 16 xfailed / 0 failed)

- Now: 1523 passed / 3 xfailed / 0 failed / 0 xpassed. Delta: +65 passed, −13 xfailed.
- −13 xfailed → passed (RED→GREEN, ids in §2): R-01 (1), R-02 (4), R-03 (3), R-04 (1), R-05 (1), R-08 (3).
- +49 passed: the new `tests/control/test_plan001_coordination_decision.py` (§4).
- +3 passed from replaced ids in existing modules: `tests/kernel/test_kernel_scheduler.py` `test_coordinator_schedules_workers_first_then_coordinator_last` (1) → `test_coordinator_recipe_never_takes_its_next_actor_from_the_scheduler` (3): +2; `tests/orchestration/test_collaboration_runtime.py` `test_coordinator_runtime_marks_handoff_and_threads_worker_outputs` (1) → `test_coordinator_runtime_follows_recorded_decisions_not_member_order` + `test_coordinator_runtime_fails_closed_without_a_decision` (2): +1. `test_delegation_schedules_delegator_first_then_delegates` → `test_delegation_recipe_never_takes_its_next_actor_from_the_scheduler`: 1 → 1.
- 13 + 49 + 3 = 65. The remaining 3 xfailed are the WP2b RED (§3). No other id changed status.

## 9. Diff stat and status

`git diff --stat -- src` (whole worktree = WP0R + WP1 + WP2a; per-file ownership in §6):

```
 src/hydramind/control/control_plane.py             |  10 +-
 .../control/interaction_result_binding.py          |  90 +++++-
 src/hydramind/control/interaction_state.py         | 197 ++++++++++++
 .../control/session_durable_interactions.py        | 346 ++++++++++++++++++++-
 src/hydramind/control/session_service.py           |  10 +-
 src/hydramind/kernel/__init__.py                   |   2 -
 src/hydramind/kernel/scheduler.py                  | 117 ++-----
 src/hydramind/mas/capability.py                    |   6 +-
 src/hydramind/mas/contracts.py                     |  20 --
 src/hydramind/mas/protocol_outcomes.py             |  48 +--
 src/hydramind/orchestration/agent_execution.py     |  12 +-
 .../orchestration/builtin_prompts/planner.py       |   5 +-
 .../orchestration/collaboration_interaction.py     |  70 ++---
 .../orchestration/collaboration_member.py          |   3 +
 .../orchestration/collaboration_runtime.py         | 149 +++++++--
 src/hydramind/orchestration/collaboration_team.py  |  71 +++--
 src/hydramind/orchestration/planning_payloads.py   |  52 +++-
 17 files changed, 962 insertions(+), 246 deletions(-)
```

Untracked src: `src/hydramind/orchestration/coordination_projection.py` (70 lines). `git diff --stat -- tests`: 19 files, +497/−307 (WP1 + WP2a). Untracked tests: `tests/control/test_plan001_coordination_decision.py`, `tests/orchestration/plan001_wp0r_support.py`, `tests/orchestration/test_plan001_wp0r_red.py`, `tests/orchestration/test_plan001_wp1_planner_ingestion.py`. `git status --porcelain`: 17 `M` under `src/`, 19 `M` under `tests/`, `??` for the five files above plus `docs/checkpoints/PLAN-20260809-001/`. Nothing staged; no commits.

## 10. Contract negative cases (§7) — checked

- Projection never falls back (parser returns `None`; Control rejects; `_next_adaptive_turn` raises on a non-member target rather than choosing another).
- Control never generates a decision from turn count / membership / GateResult (`_coordination_fact` only re-parses the committed bytes and requires equality with the supplied decision).
- Static recipes: no decision required or accepted; all-members completion rule verbatim (`test_static_recipe_keeps_all_members_rule_and_carries_no_decision`, R-09 controls, `test_r11_*`).
- No `in_reply_to`, no visibility filtering, no resume rewrite beyond reloading facts (WP2b).
- Safety budget: the existing round/turn caps are untouched; a coordinator without an admissible decision lands FAILED, never a fabricated completion.
- PLAN-002 recomputation / repair / retry, PLAN-003 binding, `harness/`, `gating/`: untouched.
- No commit / push / new worktree.

## 11. Open items for the gate

1. `kernel/scheduler.py` adaptive `next_turn` fail-closed was pulled forward from the WP2b list (§6) — accept or push back.
2. R-07(a)'s semantic is green on the reachable premise via the positive control; WP2b should migrate the RED onto it (and onto TEAM/COORDINATOR under D1-a) instead of re-implementing resume.
3. R-07(b) needs a support-fixture extension (parent kill at the coordinator's second admission) before it can be reached; WP2b.
