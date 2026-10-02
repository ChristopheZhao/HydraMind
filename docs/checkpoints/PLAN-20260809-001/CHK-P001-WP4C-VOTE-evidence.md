# CHK-P001-WP4C-VOTE — Evidence (executor)

- Plan: `PLAN-20260809-001`
- Slice: WP4c — VOTE leaves the executed envelope (contract `dev-notes/plans/PLAN-20260809-001-WP4-contract.md` §2 WP4c items 1–5; owner decision 2026-09-27 "去掉吧"; rationale `dev-notes/research/PLAN-20260809-001-vote-in-centralized-designs.md`)
- HEAD: `d79937a`; worktree / branch: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` / `codex/plan-20260809-001-wp0r` (WP4a + WP4b + WP4c uncommitted; nothing staged, committed or pushed)
- Interpreter: `PYTHONPATH=<worktree>/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python` (3.11.13), `-p no:cacheprovider`
- Baseline at WP4b (CHK-P001-WP4B-HUB): full suite 1533 passed / 0 failed (per-id list re-captured by the executor before any WP4c edit: 1533 PASSED); net src −182 vs HEAD
- Date: 2026-09-27

Pattern followed: the DEBATE (WP1 group D) / DELEGATION (WP2b D1-a) removals — the enum
values stay so a declaration can be named and rejected; every other vote-only symbol,
branch, field, event and prose is deleted; no compat shim (pre-1.0).

## 1. Deletion ledger (src, per file)

| File | Deleted | Kept / changed |
|---|---|---|
| `mas/capability.py` | `CollaborationMode.VOTE` from `EXECUTED_MODES`; `AggregationStrategy.VOTE` from `EXECUTED_AGGREGATIONS`; `ArbitrationStrategy.MAJORITY` from `EXECUTED_ARBITRATIONS`; `(VOTE, BROADCAST)` from `EXECUTED_MODE_TOPOLOGY_PAIRS` | comment block explains the WP4c exit and the "aggregation option of BROADCAST" future shape; `executed_protocol_violations` unchanged and now names `mode='vote'`, `aggregation='vote'`, `arbitration='majority'` |
| `mas/contracts.py` | `CollaborationProtocol.vote_options` field + `_unique_vote_options` validator; the four vote clauses of `_validate_protocol_consistency` (vote ⇒ broadcast / vote-aggregation / majority; vote-aggregation ⇒ vote mode); `VOTE` from the `TeamSpec` ≥2-members check (DEBATE clause kept) | enum values `CollaborationMode.VOTE`, `AggregationStrategy.VOTE`, `ArbitrationStrategy.MAJORITY` kept; docstrings name VOTE as declared-but-rejected; recipe list = TEAM/BROADCAST, TEAM/PIPELINE |
| `mas/protocol_outcomes.py` | `canonicalize_vote`, `MemberVoteRecord`, `VoteOutcome`, `build_vote_outcome`, `member_vote_record`, the regexes, the `re` / `ArbitrationStrategy` imports (−192 / +14) | `PROTOCOL_OUTCOME_SCHEMA_VERSION`, `CoordinatorOutcome` (unchanged) |
| `mas/protocol_semantics.py` | `case AggregationStrategy.VOTE` branch of `outcome_source` (ballots in turn order); "BROADCAST (TEAM and VOTE)" docstring | `enabled_slots` / `is_complete` had no VOTE-specific branch (BROADCAST is the `case _` arm) — nothing else to delete; `members` parameter of `outcome_source` kept for signature symmetry with `enabled_slots`/`is_complete` |
| `mas/__init__.py` | 5 exports (`MemberVoteRecord`, `VoteOutcome`, `build_vote_outcome`, `canonicalize_vote`, `member_vote_record`) | — |
| `control/interaction_state.py` | `DurableProtocolOutcome.vote` field; `VoteOutcome` import; "canonicalization / tally" module prose | `coordinator` field; docstring now "exactly one `coordinator`" |
| `control/interaction_result_binding.py` | whole `aggregation is VOTE` block (options check, one-ballot-per-member, `build_vote_outcome` recompute, tie rejection, forged-vote comparison); `requested.vote is not None` clause of the coordinator branch; vote imports | coordinator recompute unchanged (PLAN-002 outcome truth); `raise ValueError("admitted aggregation is unsupported")` fallthrough kept |
| `control/session_durable_interactions.py` | `vote=` parameter of `commit_durable_interaction_result` and `_validated_protocol_outcome`; the vote/coordinator mutual-exclusion `DurableInteractionConflictError`; `"vote"` key of the validated payload; `outcome.vote ==` clause of the idempotent-replay comparison; `VoteOutcome` import | — |
| `control/session_service.py`, `control/control_plane.py` | `vote=` parameter of `commit_interaction_result` (both layers) and its two/one pass-throughs; `VoteOutcome` imports | — |
| `control/models.py` | `InteractionLogEventKind.VOTE_CAST` | — |
| `observability/events.py` | `ObservationEventKind.AGENT_VOTE` | — |
| `orchestration/collaboration_contracts.py` | `vote=` parameter of the `commit_interaction_result` protocol; import | — |
| `orchestration/collaboration_events.py` | `NativeTeamEventEmitter.vote` (AGENT_VOTE emit with `vote` / `vote_canonical` detail); `canonicalize_vote` import | — |
| `orchestration/collaboration_logging.py` | `NativeTeamInteractionLogger.vote_cast` (−24) | — |
| `orchestration/collaboration_interaction.py` | VOTE branch of `team_typed_outcome` (member_vote_record / build_vote_outcome); `VoteOutcome` in the three `protocol_outcome` annotations; imports | `team_typed_outcome -> CoordinatorOutcome | None` |
| `orchestration/collaboration_team.py` | `if team.protocol.mode is CollaborationMode.VOTE:` per-voter event + log block; the `isinstance(..., VoteOutcome)` / `isinstance(..., CoordinatorOutcome)` split of the durable commit (now `coordinator=protocol_outcome`); "undeclared vote options, a tie" comment; `CollaborationMode` / outcome imports | — |
| `orchestration/collaboration_runtime.py` | "BROADCAST / VOTE" ×2 in the class docstring | — |
| `orchestration/builtin_prompts/planner.py` | the two vote sentences of `PLANNER_SYSTEM` ("vote mode requires broadcast topology, vote aggregation, and majority arbitration; vote aggregation is only valid for vote mode") | the advertised mode / aggregation / arbitration alternations are derived from `EXECUTED_*` (verified: `_advertised_protocol_pairs`, `_INITIAL_PLAN_RESPONSE_SHAPE`) and now read `team`, `collect|coordinator_summary`, `coordinator|none` |

Not touched: `harness/`, `gating/` (no vote-only test existed there), `planning.py`, `planning_invocation.py`, `agent.py`, `goal_agent.py`, `agent_invocation.py`, `agent_execution.py`, PLAN-003 profile binding, PLAN-002 coordinator recompute.

## 2. Semantic gate: `grep -rn -i vote src/` — every remaining hit

| Hit | Justification |
|---|---|
| `mas/contracts.py:31` `VOTE = "vote"` (`CollaborationMode`) | enum value kept so a declaration is named and rejected (contract §2 item 1) |
| `mas/contracts.py:46` `VOTE = "vote"` (`AggregationStrategy`) | same |
| `mas/contracts.py:53` `MAJORITY = "majority"` (`ArbitrationStrategy`) | same (`grep -i majority`) |
| `mas/contracts.py:20-24` `CollaborationMode` docstring | names VOTE as declared-but-unexecuted, points to WP4c |
| `mas/capability.py:37-38` comment above `EXECUTED_MODES` | rejection-path rationale (mirrors the DEBATE / DELEGATION comments) |
| `mas/protocol_outcomes.py:11-12` module docstring | states that the vote surface was deleted in WP4c |

No other hit (`grep -rn -i "vote\|majority\|ballot\|tally\|electorate\|tied" src/` returns only the six lines above). `ruff` / `mypy --strict` confirm no dangling import or annotation.

## 3. Test ledger (every changed id)

### 3.1 Deleted (vote-only; no successor)

| File | Ids | Note |
|---|---|---|
| `tests/contract/test_protocol_outcomes.py` | 15 (`test_canonicalize_vote_collapses_equivalent_wording` ×7, `test_equivalent_wording_yields_one_tally_key_and_one_majority`, `test_declared_options_make_freeform_invalid_and_unable_to_win`, `test_all_invalid_yields_no_winner`, `test_tie_is_explicit_and_has_no_winner`, `test_vote_outcome_is_frozen_and_round_trips_via_as_payload`, `test_member_vote_record_without_declared_options_is_never_valid`, `test_protocol_vote_options_round_trip_through_model_dump`, `test_vote_outcome_typed_outcome_drives_payload_no_raw_text_key`) | the tested functions no longer exist; `test_coordinator_outcome_is_frozen_and_round_trips` kept |
| `tests/contract/test_plan002_outcome_truth.py` | 41: `[vote]` params of `test_conflicting_completed_replay…`, `test_bound_aggregate_round_trips_sqlite…`, `test_real_team_episode_sqlite_restart…`, `test_replay_revalidates_stored_schema…` (4); `test_first_commit_rejects_forged_aggregate…[vote-tally|vote-ballot|vote-mode]` (3); `test_required_typed_outcome…` `*-vote` (8) and `both-*-coordinator` (2: the "both outcomes supplied" case needs a second outcome kind that no longer exists); `test_unproven_vote_decision_fails_closed[missing-options|tie]` (2); `test_invalid_ballots_preserve_no_winner…`; `test_accepted_nested_vote_payloads_have_no_external_alias…` (the coordinator artifact holds one immutable `str`, so no aliasing analogue exists); `test_every_vote_fact_is_bound_to_committed_ballots` ×20 | every `[coordinator]` id kept and green — PLAN-002's coordinator recompute stays |
| `tests/contract/test_protocol_semantics_invariants.py` | 3: `…[vote/broadcast]` of `test_runtime_resolves_every_step…`, `test_runtime_schedules_nobody…`, `test_control_completes_every_recipe…` | `FOUR_RECIPES` → `EXECUTED_RECIPES` (3 recipes); no pattern list needed adjusting |
| `tests/control/test_durable_interaction.py` | `test_vote_outcome_recorded_typed_and_durable` | coordinator case kept (its `outcome.vote is None` assertion dropped with the field) |
| `tests/mas/test_contracts.py` | 3: `test_vote_mode_requires_vote_aggregation_and_broadcast_topology`, `test_vote_mode_requires_majority_arbitration`, `test_vote_aggregation_requires_vote_mode` | validators deleted; `test_autonomous_orchestration_requires_team_broadcast_and_summary` uses `mode=DEBATE` as the non-team mode (premise migration, same assertion) |
| `tests/orchestration/test_collaboration.py` | `test_vote_tallies_and_majority_picks_plurality_and_emits_agent_vote`, `test_vote_majority_tie_without_admitted_decision_fails_closed` | replaced by one fail-closed test (§3.3) |
| `tests/orchestration/test_plan001_wp0r_red.py` | `test_r11_control_declared_majority_completes_with_typed_outcome` | the vote positive control has no executed path any more |
| `tests/mas/test_capability.py` | `test_executed_protocol_violations_rejects_unsupported_mode_topology_pairs[protocol0]` | its only instance was VOTE/PIPELINE; with VOTE unexecuted the *mode* clause fires first and the executed pairs equal the full mode × topology product, so no instance can exercise the pair clause; the guard's dormancy is now asserted in `test_executed_mode_topology_matrix_names_supported_pairs` |

### 3.2 Migrated (assertion carried, premise changed) — 0 net

| Before → after | What moved |
|---|---|
| RED `test_r11b_vote_without_declared_options_reports_no_winner_on_wire` → `test_r11b_vote_team_is_rejected_at_admission_with_zero_effects` | "the wire must not manufacture a winner" → there is no vote wire: `run_fresh_hub(vote team)` is rejected at session admission, zero model actors, error names `mode='vote'`, `aggregation='vote'`, `arbitration='majority'` (shape of R-09 debate run) |
| RED `test_r11c_tie_rejection_marks_durable_interaction_failed` → `test_r11c_vote_is_omitted_from_capability_surface` | "a rejected tie is FAILED" → no tie can arise: `require_executed_team`, `validate_workflow_blueprint`, `create_session` all reject; planner advertises neither `vote` (mode, aggregation, prose) nor `majority` (shape of R-09 capability surface) |
| `test_negative_acceptance.py::test_negative_a_invalid_vote_does_not_become_majority_key` → `test_negative_a_vote_declaration_fails_closed_instead_of_degrading` | §6 case (a) keeps its slot and its GATED/CONTRACT report: the gate is now the capability guard + workflow admission naming all three axes (five cases still present) |
| `test_planner_prompt_envelope.py::…_not_debate_or_delegation` → `…_not_debate_delegation_or_vote` | `{"team","vote"}` → `{"team"}`; `"vote" in aggregation` / `"majority" in arbitration` inverted to `not in`, plus `not in PLANNER_SYSTEM` |
| `test_capability.py::test_executed_envelope_equals_full_enums_except_debate_and_delegation` → `…_except_debate_delegation_and_vote` | modes minus {DEBATE, DELEGATION, VOTE}; aggregations minus {VOTE}; arbitrations minus {MAJORITY} |
| `test_capability.py::test_all_executed_per_axis_values_pass` | VOTE recipe and MAJORITY params replaced by TEAM/PIPELINE and `arbitration=NONE` (3 ids, unchanged count) |
| `test_plan002_outcome_truth.py::test_damaged_source…[mode-*]` | foreign `protocol_mode` label `"vote"` → `"debate"` (declared, unexecuted; assertion preserved) |
| `test_collaboration_events.py::test_emitter_emits_team_events…` | `emitter.vote` call and AGENT_VOTE expectation removed (4 events) |
| `test_plan001_wp1_planner_ingestion.py::test_explicit_role_mode_and_protocol_project` | expected dump no longer has `vote_options` |
| `tests/contract/public_api_snapshot.json` | `hydramind.mas`: 5 names removed |

### 3.3 Added

| Id | Proves |
|---|---|
| `tests/mas/test_capability.py::test_vote_and_majority_are_rejected_at_require_executed_team_and_admission[vote-recipe|vote-mode|vote-aggregation|majority-arbitration]` (4) | each declared axis is named by `executed_protocol_violations`; `require_executed_team` raises `UnexecutedProtocolError` with exactly those violations; `validate_workflow_blueprint` rejects a team node declaring it (contract §5 "VOTE / MAJORITY declared ⇒ UnexecutedProtocolError at require_executed_team and workflow admission") |
| `tests/orchestration/test_collaboration.py::test_vote_team_fails_closed_before_any_member_runs` | same fail-closed shape as the DEBATE / DELEGATION executor tests: no member harness call, `AGENT_VOTE` absent from the vocabulary |
| `tests/contract/test_protocol_outcomes.py::test_vote_outcome_surface_is_gone` | none of the five vote symbols exists on the module or on `hydramind.mas`; `protocol_outcomes.__all__` is the two-name list |

`plan001_wp0r_support.py`: contained no vote helper (verified by grep) — nothing removed. `test_event_detail_schema.py`: pinned no vote event — untouched. `test_architecture_invariants.py`: the `_member_vote` / `vote_aggregation` names in `COLLABORATION_INTERACTION_FORBIDDEN_DEFS` are a must-not-reappear freeze list and remain correct — untouched.

## 4. Counts

| Module | Before | After |
|---|---|---|
| RED `test_plan001_wp0r_red.py` | 28 | **27** (−3 vote cases +2 migrated successors); `--runxfail` 27/27 |
| `test_plan001_coordination_decision.py` | 59 | 59 |
| `test_plan001_wp2b_ownership.py` | 9 | 9 |
| `test_protocol_semantics_invariants.py` | 20 | **17** (−3 `vote/broadcast` params) |
| `test_plan002_outcome_truth.py` | 117 | 76 (every `[coordinator]` id kept) |
| `test_protocol_outcomes.py` | 16 | 2 |
| `test_capability.py` | 17 | 20 |
| `test_contracts.py` | 13 | 10 |
| `test_collaboration.py` | 17 | 16 |
| `test_durable_interaction.py` | 9 | 8 |
| `test_negative_acceptance.py` | 6 | 6 |
| `test_planner_prompt_envelope.py` | 4 | 4 |
| **full suite** | **1533 passed / 0 failed** | **1472 passed / 0 failed** |

Full-suite delta vs 1533: −72 removed (§3.1: 15 + 41 + 3 + 1 + 3 + 2 + 1 + 1 = 67; §3.2 renamed-away: 5 — R-11b, R-11c, negative (a), planner envelope, capability envelope) +11 added (§3.2 renamed-to: 5; §3.3: 6) = **−61 → 1472**. Per-id diff of the two `-rA` runs saved by the executor (`baseline_ids.txt` / `after_ids.txt`); the six "ERROR" lines the id-grep picked up in the after-run are captured `hydramind.observability` log lines from the memory-failure tests, not test errors (0 `FAILED`/`ERROR tests…` entries).

## 5. Net line delta

| Scope | Lines |
|---|---|
| tracked `src` vs HEAD (`git diff --numstat -- src`) | +768 / −1770 = −1002 (27 files) |
| untracked `mas/protocol_semantics.py` / `mas/coordination_decision.py` / `builtin_prompts/orchestrator.py` | 276 / 160 / 36 = 472 |
| **net src vs HEAD** | **−530** |
| WP4b state | −182 |
| **WP4c delta** | **−348** (S3 net ≤ 0 met) |
| tracked `tests` vs HEAD | +1049 / −1750 = −701 (WP4b −284 → WP4c −417) |

`git diff --stat -- src` (tail): `27 files changed, 768 insertions(+), 1770 deletions(-)`.

## 6. Gates

| Gate | Result |
|---|---|
| `ruff check src tests --no-cache` | All checks passed |
| `mypy --strict src` | Success: no issues found in 150 source files |
| `git diff --check` | clean |
| `grep -rn -i vote src/` | 6 lines, all enum values / naming-and-rejection prose (§2) |
| RED module | 27 passed (plain and `--runxfail`) |
| coordination decision / wp2b / protocol-semantics invariants | 59 / 9 / 17 passed |
| full suite | 1472 passed / 0 failed |
| git state | nothing staged, committed or pushed |

## 7. Docs (worktree)

| File | Change |
|---|---|
| `docs/architecture/90-decisions.md` ADR-0013 | Decision bullet: declared recipes = TEAM/BROADCAST, TEAM/PIPELINE; realized-names bullet: "holds the declared pairs"; new Consequences bullet: "VOTE as a mode left the executed envelope (PLAN-20260809-001 WP4c, 2026-09-27) … if ever needed, voting is an aggregation option of the declared BROADCAST recipe, undecided allowed, next step decided by the orchestrator" |
| `docs/architecture/40-orchestration.md` §7 | recipe list = TEAM/BROADCAST, TEAM/PIPELINE; DEBATE, DELEGATION and VOTE declared-but-unexecuted (WP1 / WP2b / WP4c) with the aggregation-option sentence; §9 "debate/vote/arbitrated routing is a later slice" → debate/arbitrated routing not executed (DP-20260815-001), VOTE left as a mode |
| `examples/native_team/README.md` | protocol comments: `mode: team (vote/debate/delegation fail closed)`, aggregation `collect | coordinator_summary`, arbitration `coordinator | none`; executed-envelope note names `vote` as fail-closed |
| `src/hydramind/mas/capability.py` | comment (§1) |

Left as historical record (not rewritten): ADR-0007 / 0008 / 0009 / 0010 bodies in `90-decisions.md` (lines 206–452: "agent/message/turn/handoff/vote", "COLLECT/COORDINATOR_SUMMARY/VOTE", "MAJORITY/VOTE tally") — accepted ADRs are amended by pointer, and ADR-0013's new consequence is that pointer; `95-execution-harness-correction.md:531` ("protocol outcome records for vote/debate/coordinator modes") — historical correction list. The "VOTE tie deadlock" follow-up wording appears only in prior checkpoint evidence (`CHK-P001-ACCEPT-v2-evidence.md:38`, `CHK-P001-WP4A-RELOCATE-evidence.md:147`, `CHK-P001-WP4B-HUB-evidence.md:29`) and in the main repo's `dev-notes` (read-only); those records are not edited — **the follow-up is closed here: with no VOTE mode, no tie, no arbitration deadlock and no `interaction FAILED`-on-tie path exists.** Acceptance re-run (v3) is the lead's next step per contract §2 item 5.

## 8. Deviations / judgement calls

1. `test_capability.py::…_rejects_unsupported_mode_topology_pairs` deleted rather than migrated: the pair clause of `executed_protocol_violations` cannot be reached by any instance once the executed pairs equal the full executed product; kept in code as the guard for future enum values and its dormancy is asserted (§3.1).
2. `test_plan002_outcome_truth.py::test_required_typed_outcome…[both-*-coordinator]` deleted with the vote params: "both kinds supplied" requires a second outcome kind; `DurableProtocolOutcome` now carries only `coordinator`.
3. `test_negative_acceptance.py` case (a) migrated instead of deleted so the §6 five-case structure and the GATED report exercise survive (§3.2).
4. `outcome_source(protocol, members, facts)` keeps its unused `members` parameter for signature symmetry with the other `protocol_semantics` functions and their Control / runtime call sites; `mypy --strict` and `ruff` accept it.
