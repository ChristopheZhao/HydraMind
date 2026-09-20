# CHK-P001-WP1-BOUNDARY — Executor evidence (groups A–D boundary fixes)

- Plan: `PLAN-20260809-001` / slice `WP1`
- Contract: `dev-notes/plans/PLAN-20260809-001-WP1-contract.md` (accepted 2026-09-06; §2 groups, §4 done signals, §6 negative cases binding)
- Prerequisite gate: `docs/checkpoints/PLAN-20260809-001/CHK-P001-WP0R-RED-gate.json` (pass)
- Base SHA: `ad3b56e2e7bdc5a16381125d421de158dda6d94e` (`main@ad3b56e`, "docs(checkpoint): record PLAN-002 execution truth gates")
- Worktree: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r`, branch `codex/plan-20260809-001-wp0r`
- Executor: WP1 sub-agent (Claude), 2026-09-09 → 2026-09-10; continues a first executor that had landed part of group A (`planning_payloads.py` role / execution_mode / explicit protocol) before being cut off
- Nothing committed, staged or pushed. `control/`, `harness/`, `gating/` untouched. `DP-20260815-001` untouched.
- Scope: this file is the executor's evidence only; the main-side independent review lands separately as `CHK-P001-WP1-BOUNDARY-independent.md` / `CHK-P001-WP1-BOUNDARY-gate.json`.

## 1. Interpreter / path proof

```
cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r
PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1 /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -c "import hydramind; print(hydramind.__file__)"
→ /mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r/src/hydramind/__init__.py
```

The base-line collection (§7) was run from the main worktree with `PYTHONPATH=$PWD/src`, which resolves to `/mnt/d/code/agent/framework/HydraMind/src/hydramind/__init__.py` at `ad3b56e` (read-only; no file in the main worktree was modified).

## 2. Production changes per group (`git diff -- src`, line numbers are post-change)

### Group A — planner ingestion states semantics or fails closed (R-11(a) ×3)

| File | Lines | Before (`ad3b56e`) | After |
|---|---|---|---|
| `src/hydramind/orchestration/planning_payloads.py` | 162 | `role=_optional_string(...) or "executor"` | `role=_required_string(...)` — absent / non-string / blank raises `ValueError("task 'k' role is required" / "must be a string" / "must not be empty")` |
| same | 189–224 | `team_from_payload` validated the dict with `strict=True`; a missing `protocol` (or a partial one) took the `CollaborationProtocol` field defaults TEAM/BROADCAST/COLLECT/COORDINATOR | `_require_explicit_protocol` runs before validation: `protocol` must be an object carrying all of `mode`, `topology`, `aggregation`, `arbitration`; a miss raises `ValueError("task 'k' team is missing protocol; …" / "… protocol is missing explicit field(s): ['arbitration']")`; a non-object team raises too |
| same | 243–257 | `_execution_mode(None)` returned `NodeExecutionMode.DIRECT` | raises `ValueError("task 'k' is missing execution_mode; expected one of direct\|subagent\|team")` |
| same | 265–276 | — | `_required_string` helper (no inference, no defaulting) |
| `src/hydramind/orchestration/builtin_prompts/planner.py` | 65–68 | prompt only listed the response shape | `PLANNER_SYSTEM` now states: "Every task must state role and execution_mode, and every team must state protocol.mode, topology, aggregation and arbitration explicitly; omitted fields are not defaulted and make the plan unexecutable." |

Repair pass: **no change** to `planning.py` / `planning_invocation.py`. The new `ValueError`s are raised inside `_execution_plan_from_payload` / `_plan_delta_from_payload`, which is exactly what the existing `except ValueError as first_error:` in `ModelGoalPlanner.initial_plan` / `revise_plan` catches before calling `repair_planner_json(phase="semantic_repair")`. The cumulative `repair_count` gate (`planning_invocation.py:76–79`) and the retry loop are untouched; `max_json_repairs=0` fails closed without a second provider call (proven in `tests/orchestration/test_plan001_wp1_planner_ingestion.py`).

Planner-side contract field defaults **kept** (`planning_contracts.py:57` `role="executor"`, `:64` `execution_mode=DIRECT`): `PlanTaskSpec` is not fed solely by model output — it is constructed by `GoalSpec.suggested_tasks` (user recipe), by `PlanTaskSpec.from_workflow_node` (recovery from the admitted blueprint, where `execution_mode` is already required at `:132–135`) and by hand in tests. Per the contract's accepted design boundary those are user/static defaults, not model-output ingestion. `CollaborationProtocol` field defaults in `mas/contracts.py` kept for the same reason (public API / static recipes). `workflow_contract.py:99` untouched (out of scope by contract and by whitelist).

### Group B — vote wire payload without declared options (R-11(b))

| File | Lines | Before | After |
|---|---|---|---|
| `src/hydramind/mas/protocol_outcomes.py` | 203–217 | `member_vote_record`: `if declared_options: valid = canonical in allowed else: valid = bool(canonical)` (back-compat branch) | branch deleted: `valid = bool(canonical) and canonical in allowed`; with no declared options `allowed` is empty so every ballot is `valid=False` |
| same | 62–65, 146–149 | docstrings described the back-compat rule | docstrings state the option-required rule |
| `src/hydramind/orchestration/collaboration_interaction.py` | (deleted, was 229–244) | `member_vote(result)` built a record with `declared_options=()` | deleted — unreferenced in `src/` and `tests/` (grep), and after B it could only ever produce invalid records; `MemberVoteRecord` import dropped accordingly |
| same | 233–237 | `vote_aggregation` docstring | states: without declared options every ballot is invalid, payload carries `winner=None` and `tally={}`; a tie also carries no winner |

Effect on the orchestration wire payload (`team_collaboration_payload → aggregate_results → vote_aggregation`): with `vote_options=()` the payload is `{"winner": None, "winner_count": 0, "tally": {}, "tie": False, "invalid": [all ballots], "votes": [all ballots]}`. Control's existing rejection `interaction_result_binding.py:87–88` ("vote aggregation requires admitted explicit options") is unchanged and still fires at commit, which now also lands the durable interaction in FAILED through group C.

### Group C — tie honesty and failure path (R-11(c))

| File | Lines | Before | After |
|---|---|---|---|
| `src/hydramind/mas/protocol_outcomes.py` | 169–181 | on a shared top count: `winner = top_options[0]` (alpha-first), `winner_count = top_count`, `tie=True`, `tied_options` | `if len(top_options) > 1: tie=True; tied_options=…` and `winner` stays `None`, `winner_count` stays `0`; only a unique top count sets a winner. `tally` and `tied_options` are kept intact |
| same | 84–90 | `VoteOutcome` docstring promised a deterministic alpha-first winner on tie | promises no winner on tie |
| `src/hydramind/orchestration/collaboration_team.py` | 217–240 (moved from 245–259) | `commit_interaction_result` was called after the `try/except` and after `invocation_completed` / `interaction_completed` were announced; a Control rejection propagated with the durable interaction left RUNNING | the durable commit now sits at the end of the `try` block, immediately after `team_typed_outcome`. The **existing** `except Exception as exc:` (lines 241–255) therefore handles it exactly as it handles a member failure: `interaction_log.interaction_failed(...)`, `self._durable.fail_interaction(...)`, then bare `raise` of the original exception. Completion events/logs (`invocation_completed`, `interaction_completed`) are emitted only after Control has accepted the result |

Observable consequences: Control's tie rejection (`interaction_result_binding.py:103–104`, unchanged) now yields durable `InteractionStatus.FAILED` (R-11(c) green); the raised `DurableInteractionConflictError` is unchanged in type and message, so the session still ends FAILED as before (`test_vote_majority_tie_without_admitted_decision_fails_closed` in `tests/orchestration/test_collaboration.py` still passes unmodified). No exception is swallowed (§6 negative case). Control's `interaction_result_binding.py` not touched.

### Group D — DEBATE leaves the executed capability surface (R-09 ×2)

| File | Lines | Before | After |
|---|---|---|---|
| `src/hydramind/mas/capability.py` | 28–38 | `EXECUTED_MODES = {TEAM, DELEGATION, DEBATE, VOTE}` | `{TEAM, DELEGATION, VOTE}` + comment pointing at `DP-20260815-001` |
| same | 60–68 | pair set contained `(DEBATE, BROADCAST)` | removed; pairs are TEAM/BROADCAST, TEAM/PIPELINE, TEAM/COORDINATOR, VOTE/BROADCAST, DELEGATION/COORDINATOR |
| `src/hydramind/kernel/scheduler.py` | (deleted, was 123–152), 179–187, 4–8, 23 | `DebateStrategy` class, `debate_rounds` import, `(DEBATE, BROADCAST): DebateStrategy()` dispatch entry, docstring naming DEBATE as a future topology | all removed; `_STRATEGIES` has five entries equal to `EXECUTED_MODE_TOPOLOGY_PAIRS` (lock-step test still green) |
| `src/hydramind/mas/contracts.py` | (deleted, was 10–11, 112–113, 150–161) | `DEFAULT_DEBATE_ROUNDS`, `_DEBATE_ROUNDS_METADATA_KEY`, `debate_rounds()`, and the `if self.mode is DEBATE: debate_rounds(self)` validator branch | all removed. `CollaborationMode.DEBATE` enum value **kept** so a planner/user can name it and be rejected by the capability guard (R-09 relies on constructing the protocol); the generic "vote/debate needs ≥2 members" rule at `:215–221` kept (validation only, no behavior) |
| `src/hydramind/kernel/__init__.py` | 16–26, 28–44 | re-exported `DebateStrategy` | export removed (see §8 deviation) |
| `src/hydramind/orchestration/builtin_prompts/planner.py` | (derived) | `_advertised(EXECUTED_MODES)` and `_advertised_protocol_pairs()` rendered `debate` and `debate/broadcast` | derived from the sets, so both disappear without a code change; asserted by `test_planner_prompt_advertises_executed_modes_and_not_debate` (`"debate" not in PLANNER_SYSTEM`) and by R-09 |

Fail-closed points that now reject DEBATE with `UnexecutedProtocolError("… mode='debate' is not executed")` (a `ValueError`): `require_executed_team` (projection `planning_contracts.py:84`, workflow admission `workflow_contract.py:116`, executor backstop `collaboration_team.py:72`), `select_strategy`, and `SessionService.create_session` via blueprint validation. No Debate behavior, registry or plugin point remains; `grep -rni debate src/` leaves only the enum value, the ≥2-members validation, the capability comment and a quoted architecture sentence in the `protocol_outcomes` module docstring.

## 3. RED → GREEN (`tests/orchestration/test_plan001_wp0r_red.py`)

Only the seven WP1 cases lost their `xfail(strict=True)` marker (replaced by a one-line `# GREEN since PLAN-001 WP1 group X` comment). Assertions were not weakened; one test body changed (noted).

| RED id | Test | Base (`--runxfail`) | Now | Note |
|---|---|---|---|---|
| R-09 | `test_r09_debate_broadcast_is_omitted_from_capability_surface` | FAILED | PASSED | body unchanged |
| R-09 | `test_r09_debate_team_run_produces_zero_child_effects` | FAILED | PASSED | body **strengthened**: WP1 rejects the team at session admission, so `run_fresh_hub` raises before any hub exists. The test now catches that `ValueError`, still asserts `actors == ()`, and additionally asserts the rejection names `debate`. The original body could not execute the fail-closed path it demanded (it errored inside the helper) |
| R-11(a) | `test_r11a_planner_payload_without_semantics_does_not_project[role]` | FAILED | PASSED | body unchanged |
| R-11(a) | `…[execution_mode]` | FAILED | PASSED | body unchanged |
| R-11(a) | `…[protocol]` | FAILED | PASSED | body unchanged |
| R-11(b) | `test_r11b_vote_without_declared_options_reports_no_winner_on_wire` | FAILED | PASSED | body unchanged, including the module-level `team_invocation_result` spy (kept: the wire payload is only observable there) |
| R-11(c) | `test_r11c_tie_rejection_marks_durable_interaction_failed` | FAILED | PASSED | body unchanged |

Positive controls `test_r09_control_static_team_recipes_stay_executable[broadcast|pipeline]`, `test_r10_every_child_effect_is_admitted_gated_and_committed[×2]`, `test_r11_control_declared_majority_completes_with_typed_outcome` and all other controls/sentinels: PASSED (16 passed total).

### R-01..R-08 still RED (untouched markers, `--runxfail` → exactly these 16 fail)

```
test_r01_first_child_effect_is_the_coordinator
test_r02_assignment_target_selects_the_only_worker[worker_a-team/coordinator]
test_r02_assignment_target_selects_the_only_worker[worker_a-delegation/coordinator]
test_r02_assignment_target_selects_the_only_worker[worker_b-team/coordinator]
test_r02_assignment_target_selects_the_only_worker[worker_b-delegation/coordinator]
test_r03_missing_or_invalid_decision_yields_zero_worker_effects[empty-]
test_r03_missing_or_invalid_decision_yields_zero_worker_effects[malformed-…]
test_r03_missing_or_invalid_decision_yields_zero_worker_effects[unknown_member-…]
test_r04_subset_selection_returns_to_coordinator
test_r05_first_round_conclude_completes_without_worker_effects
test_r06_delegate_does_not_read_peer_worker_output
test_r07_resume_after_assignment_commit_executes_only_the_assigned_worker
test_r07_resume_after_worker_commit_returns_to_coordinator
test_r08_invalid_durable_coordination_fact_fails_closed_before_worker_effect[unknown_member]
test_r08_invalid_durable_coordination_fact_fails_closed_before_worker_effect[cross_interaction]
test_r08_invalid_durable_coordination_fact_fails_closed_before_worker_effect[producer_outcome_mismatch]
```

`grep -c "xfail(" tests/orchestration/test_plan001_wp0r_red.py` → 10 (9 decorators on R-01..R-08 + the module docstring mention), unchanged from WP0R for those nine.

## 4. New tests

`tests/orchestration/test_plan001_wp1_planner_ingestion.py` (12 cases, group A positive/negative controls):

- `test_explicit_role_mode_and_protocol_project` — explicit role/mode/full protocol still projects, protocol round-trips exactly.
- `test_partial_protocol_names_the_missing_axis[mode|topology|aggregation|arbitration]` — one missing axis fails closed and the error names it.
- `test_missing_semantics_are_not_inferred[×4]` — missing role, blank role, missing execution_mode, team without protocol: `ValueError`, nothing inferred.
- `test_semantic_repair_supplying_the_missing_field_once_succeeds` — first output lacks `execution_mode`, the `semantic_repair` turn supplies it → plan projects; diagnostics `phases == ["initial", "semantic_repair"]`, `repair_count == 1`, exactly 2 provider invocations, the repair prompt carries the precise reason.
- `test_second_miss_after_semantic_repair_fails_closed` — repair output still lacks `role` → `ValueError("… role is required; planner plan repair failed: …")`, exactly 2 invocations (PLAN-002 budget unchanged).
- `test_repair_budget_zero_fails_closed_without_a_second_call` — `max_json_repairs=0` → 1 invocation, `ValueError`.

Group B/C/D behavior is additionally pinned by the replaced tests listed in §5.

## 5. Existing-test modification ledger

Every change below is a semantic change forced by §2, not an assertion weakening: each replaced assertion is inverted or strengthened against the new contract, or a model-output fixture is completed with the fields a real planner must now emit (the assertion under test is untouched).

| File | Test | Change | Why it is semantic, not weakening |
|---|---|---|---|
| `tests/contract/test_protocol_outcomes.py` | `test_member_vote_record_back_compat_any_nonempty_is_valid` → `test_member_vote_record_without_declared_options_is_never_valid` | `valid is True` → `valid is False`; adds `tally == {}`, `winner is None`, both records in `invalid` | group B deletes the back-compat rule; the test now pins its absence |
| same | `test_tie_is_explicit_with_deterministic_winner` → `test_tie_is_explicit_and_has_no_winner` | `winner == "aaa"`, `winner_count == 1` → `winner is None`, `winner_count == 0`; adds `tally == {"aaa":1,"bbb":1}` and payload check; declares options | group C: a tie has no winner |
| same | `test_equivalent_wording_yields_one_tally_key_and_one_majority`, `test_vote_outcome_is_frozen_and_round_trips_via_as_payload`, `test_vote_outcome_typed_outcome_drives_payload_no_raw_text_key` | ballots now carry `declared_options` | group B: without options nothing is tallied, so the canonicalization/round-trip properties must be exercised under a declared option set; assertions unchanged |
| `tests/mas/test_capability.py` | `test_all_per_axis_values_are_now_executed` → `test_all_executed_per_axis_values_pass` | DEBATE param removed (and a duplicated VOTE param dropped) | group D |
| same | `test_executed_envelope_equals_full_enums` → `test_executed_envelope_equals_full_enums_except_debate` | `EXECUTED_MODES == full enum` → `== full enum − {DEBATE}` plus `DEBATE not in EXECUTED_MODES` | group D |
| same | `test_executed_mode_topology_matrix_names_supported_pairs` | `(DEBATE, BROADCAST)` removed from the expected set; adds "no DEBATE pair" assertion | group D |
| same | `test_executed_protocol_violations_rejects_unsupported_mode_topology_pairs` | DEBATE/PIPELINE + DEBATE/COORDINATOR (which now trip the MODE clause) replaced by `model_construct`-built VOTE/PIPELINE and DELEGATION/BROADCAST; team built with `TeamSpec.model_construct` | after D every pairing a validated protocol can express is executed (VOTE forces BROADCAST, DELEGATION forces COORDINATOR), so the pair clause is only reachable on unvalidated instances; the pure predicate and `require_executed_team` are still asserted on it |
| same | new `test_debate_is_rejected_on_every_topology[×3]` | — | pins the mode-level rejection message on all three topologies |
| same | `test_require_executed_team_passes_for_debate_after_s100` → `test_require_executed_team_fails_closed_for_debate` | passes → `raises UnexecutedProtocolError` | group D |
| `tests/orchestration/test_planner_prompt_envelope.py` | `test_planner_prompt_advertises_all_modes_after_s100` → `test_planner_prompt_advertises_executed_modes_and_not_debate` | "debate" removed from the expected list; adds `"debate" not in mode choices` and `not in PLANNER_SYSTEM` | group D |
| same | `test_planner_system_prompt_names_protocol_combination_rules` | adds two substring assertions for the new explicit-field sentence | group A (strengthening) |
| `tests/kernel/test_kernel_scheduler.py` | `test_select_strategy_returns_debate_for_debate_protocol`, `test_debate_round_robins_members_for_default_two_rounds`, `test_debate_respects_rounds_metadata`, `test_debate_rejects_invalid_rounds_before_scheduler[×4]`, `test_debate_visible_messages_include_full_transcript`, helper `_debate_interaction` | deleted; replaced by `test_debate_is_not_dispatched_and_has_no_strategy` (`not hasattr(scheduler, "DebateStrategy")`, no DEBATE dispatch entry, `select_strategy` raises with the mode message) | group D: the behavior under test no longer exists by contract |
| same | `test_select_strategy_fails_closed_for_unsupported_combo` | DEBATE params → `model_construct` VOTE/PIPELINE, DELEGATION/BROADCAST | same reason as the capability pair test |
| `tests/orchestration/test_collaboration.py` | `test_debate_runs_rounds_with_every_member_reading_transcript`, `test_debate_honors_explicit_rounds_metadata` | deleted; replaced by `test_debate_team_fails_closed_before_any_member_runs` (`UnexecutedProtocolError` at workflow admission, `backend.seed_by_role == {}`) | group D |
| `tests/mas/test_contracts.py` | `test_debate_rounds_metadata_defaults_and_accepts_positive_integer`, `test_debate_rounds_metadata_must_be_positive_integer[×4]` | deleted; replaced by `test_debate_carries_no_rounds_semantics` (`debate_rounds` / `DEFAULT_DEBATE_ROUNDS` gone; metadata is opaque) | group D |
| `tests/contract/public_api_snapshot.json` | `hydramind.kernel` | `"DebateStrategy"` entry removed | group D; the snapshot pins intentional exports and the export is intentionally gone (§8) |
| `tests/orchestration/test_planning_payloads.py` | `test_execution_plan_payload_rejects_undeclared_tools`, `test_execution_plan_payload_preserves_native_team_and_goal_artifacts`, `test_plan_delta_payload_uses_feedback_when_refs_omitted`, `test_planner_payload_rejects_non_string_list_items` | model-output fixtures gain `role` / `execution_mode: direct`; the team fixture gains an explicit protocol (team/broadcast/collect/none) | group A: the fixtures are planner output and must now state semantics; the assertions (undeclared tool, team preserved, feedback refs, non-string items) are unchanged and still reached |
| `tests/orchestration/test_model_goal_planner.py` | 10 tests (`builds_execution_plan_from_json`, `injects_opted_in_memory_context`, `requires_policy_opt_in_for_memory_context`, `preserves_goal_expected_artifacts`, `retries_transient_invoke_failure`, `accepts_embedded_json_object`, `repairs_non_json_response`, `repairs_json_with_missing_tasks`, `rejects_undeclared_tools`, `builds_plan_delta_from_feedback`) | scripted planner JSON gains `execution_mode: direct` (and `role` where absent) | group A, same reason; assertions unchanged |
| `tests/test_cli_runtime.py` | `_plan_turn` helper + 12 inline scripted-planner JSON sites (20 tests) | helper emits `execution_mode: direct` for each scripted task unless the scenario sets one; inline fixtures gain the field | group A, same reason; assertions unchanged |
| `tests/runtime/test_worker_host.py` (`_plan_turn`), `tests/runtime/test_goal_memory_context_runtime.py`, `tests/runtime/test_goal_execution_binding.py`, `tests/runtime/test_execution_sot_wp0_red.py` (`_plan_turn` fixture only; PLAN-003 RED markers untouched), `tests/integration/test_memory_episode_wiring.py`, `tests/orchestration/test_planning_quality_contract.py` | scripted planner fixtures | gain `execution_mode: direct` | group A, same reason; assertions unchanged |

Not modified although listed in audit §8: `tests/orchestration/test_native_mas_planning.py` (its team payloads already declare a full protocol; passes unchanged), `tests/orchestration/test_dead_surface_freeze.py` (passes unchanged), `tests/contract/test_public_api_snapshot.py` (test code unchanged; only the JSON snapshot moved).

## 6. Commands and exit codes

All from the worktree root with `PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1` and `PY=/mnt/d/code/agent/framework/HydraMind/.venv/bin/python`.

| # | Command | Result | Exit |
|---|---|---|---|
| 1a | `PY -m pytest tests/orchestration/test_plan001_wp0r_red.py -q -p no:cacheprovider` | `16 passed, 16 xfailed` | 0 |
| 1b | same `--runxfail` | `16 failed, 16 passed` — the 16 failures are exactly the R-01..R-08 ids in §3 | 1 (expected) |
| 2 | `PY -m pytest tests/orchestration/test_collaboration.py tests/orchestration/test_interaction_resume.py tests/orchestration/test_s4_owner_boundary_red.py tests/control/test_durable_interaction.py tests/mas tests/kernel tests/contract/test_plan002_outcome_truth.py tests/contract/test_protocol_outcomes.py tests/orchestration/test_native_team_e2e.py tests/orchestration/test_collaboration_runtime.py tests/orchestration/test_native_mas_planning.py tests/orchestration/test_dead_surface_freeze.py tests/orchestration/test_planner_prompt_envelope.py tests/orchestration/test_planning_payloads.py tests/orchestration/test_model_goal_planner.py tests/contract/test_public_api_snapshot.py tests/contract/test_architecture_invariants.py tests/orchestration/test_plan001_wp1_planner_ingestion.py -q -p no:cacheprovider` | `365 passed` | 0 |
| 3 | `PY -m pytest tests -q -p no:cacheprovider` | `1458 passed, 16 xfailed` (0 failed) | 0 |
| 4a | `/mnt/d/code/agent/framework/HydraMind/.venv/bin/ruff check src tests --no-cache` | `All checks passed!` | 0 |
| 4b | `PY -m mypy --strict src` | `Success: no issues found in 149 source files` | 0 |
| 5 | `git diff --stat -- src` / `git status --porcelain` | see §8 | 0 |

Intermediate runs (kept for traceability): the first full run after the src changes showed 41 failures, all `task '…' is missing execution_mode` from scripted-planner fixtures outside the focused set (runtime / cli / integration / quality-contract); they were resolved by the fixture completions in §5 and the suite was re-run to the clean result above.

## 7. Full-suite delta vs base `ad3b56e`

Collected ids (`pytest --co -q`): base 1441, worktree 1474.

- Base outcome on WSL (lead-reported): 1440 passed / 1 failed (`tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid`). In this worktree that module passes (`5 passed`) — the file is unmodified here; the difference is environmental/historical and not caused by WP1.
- Worktree outcome: 1458 passed, 16 xfailed, 0 failed.
- Added: 32 (WP0R RED module, untracked since WP0R) + 12 (`test_plan001_wp1_planner_ingestion.py`) + 14 replacements listed below.
- Removed (25): `test_protocol_outcomes.py::{test_member_vote_record_back_compat_any_nonempty_is_valid, test_tie_is_explicit_with_deterministic_winner}`; `test_kernel_scheduler.py::{test_select_strategy_returns_debate_for_debate_protocol, test_debate_round_robins_members_for_default_two_rounds, test_debate_respects_rounds_metadata, test_debate_rejects_invalid_rounds_before_scheduler[×4], test_debate_visible_messages_include_full_transcript}`; `test_capability.py::{test_all_per_axis_values_are_now_executed[×5], test_executed_envelope_equals_full_enums, test_require_executed_team_passes_for_debate_after_s100}`; `test_contracts.py::{test_debate_rounds_metadata_defaults_and_accepts_positive_integer, test_debate_rounds_metadata_must_be_positive_integer[×4]}`; `test_collaboration.py::{test_debate_honors_explicit_rounds_metadata, test_debate_runs_rounds_with_every_member_reading_transcript}`; `test_planner_prompt_envelope.py::test_planner_prompt_advertises_all_modes_after_s100`.
- Added replacements (14): `test_protocol_outcomes.py::{test_member_vote_record_without_declared_options_is_never_valid, test_tie_is_explicit_and_has_no_winner}`; `test_kernel_scheduler.py::test_debate_is_not_dispatched_and_has_no_strategy`; `test_capability.py::{test_all_executed_per_axis_values_pass[×3], test_debate_is_rejected_on_every_topology[×3], test_executed_envelope_equals_full_enums_except_debate, test_require_executed_team_fails_closed_for_debate}`; `test_contracts.py::test_debate_carries_no_rounds_semantics`; `test_collaboration.py::test_debate_team_fails_closed_before_any_member_runs`; `test_planner_prompt_envelope.py::test_planner_prompt_advertises_executed_modes_and_not_debate`.
- Every other test id is unchanged and its outcome is PASSED in both.

## 8. Whitelist check, `git diff --stat -- src`, status

```
 src/hydramind/kernel/__init__.py                   |  2 -
 src/hydramind/kernel/scheduler.py                  | 43 ++----------------
 src/hydramind/mas/capability.py                    |  6 ++-
 src/hydramind/mas/contracts.py                     | 20 ---------
 src/hydramind/mas/protocol_outcomes.py             | 48 ++++++++++----------
 .../orchestration/builtin_prompts/planner.py       |  5 ++-
 .../orchestration/collaboration_interaction.py     | 27 +++--------
 src/hydramind/orchestration/collaboration_team.py  | 40 ++++++++++-------
 src/hydramind/orchestration/planning_payloads.py   | 52 ++++++++++++++++++++--
 9 files changed, 114 insertions(+), 129 deletions(-)
```

Whitelist compliance: 8 of 9 files are on the WP1 whitelist. Not touched: `planning_contracts.py` (defaults kept, see group A), `planning.py` (repair pass triggers as-is), `mas/__init__.py` (no export change needed). `control/`, `harness/`, `gating/` untouched.

**One deviation — `src/hydramind/kernel/__init__.py` (−2 lines, export only).** Deleting `DebateStrategy` per the group D instruction ("prefer deleting and updating the snapshot over leaving dead code") requires dropping its re-export from the kernel package, otherwise the package fails to import. This is the same export-only nature the whitelist allows for `mas/__init__.py`. The alternative (keep an unregistered `DebateStrategy` class in `scheduler.py`) would leave exactly the dead surface §6 forbids. Flagged for the independent review to accept or reverse.

`git status --porcelain` (nothing staged):

```
 M src/hydramind/kernel/__init__.py
 M src/hydramind/kernel/scheduler.py
 M src/hydramind/mas/capability.py
 M src/hydramind/mas/contracts.py
 M src/hydramind/mas/protocol_outcomes.py
 M src/hydramind/orchestration/builtin_prompts/planner.py
 M src/hydramind/orchestration/collaboration_interaction.py
 M src/hydramind/orchestration/collaboration_team.py
 M src/hydramind/orchestration/planning_payloads.py
 M tests/contract/public_api_snapshot.json
 M tests/contract/test_protocol_outcomes.py
 M tests/integration/test_memory_episode_wiring.py
 M tests/kernel/test_kernel_scheduler.py
 M tests/mas/test_capability.py
 M tests/mas/test_contracts.py
 M tests/orchestration/test_collaboration.py
 M tests/orchestration/test_model_goal_planner.py
 M tests/orchestration/test_planner_prompt_envelope.py
 M tests/orchestration/test_planning_payloads.py
 M tests/orchestration/test_planning_quality_contract.py
 M tests/runtime/test_execution_sot_wp0_red.py
 M tests/runtime/test_goal_execution_binding.py
 M tests/runtime/test_goal_memory_context_runtime.py
 M tests/runtime/test_worker_host.py
 M tests/test_cli_runtime.py
?? docs/checkpoints/PLAN-20260809-001/
?? tests/orchestration/plan001_wp0r_support.py
?? tests/orchestration/test_plan001_wp0r_red.py
?? tests/orchestration/test_plan001_wp1_planner_ingestion.py
```

## 9. Done-signal checklist (contract §4)

- [x] R-11(a) ×3, R-11(b), R-11(c), R-09 ×2 plain green, markers removed, assertions not weakened (R-09 run test strengthened, §3).
- [x] R-01..R-08 strict xfail; `--runxfail` fails exactly those 16.
- [x] R-10 ×2 and all positive controls green.
- [x] Every existing-test change listed with a semantic justification (§5), including all six audit-§8 files.
- [x] Focused regression green (365); full suite 1458 passed / 0 failed / 16 xfailed; ruff and strict mypy clean.
- [x] `src` touches within §2 files, plus the flagged export-only `kernel/__init__.py` line removal (§8).
- [x] No new durable field, no coordination fact, no Control decision; `DP-20260815-001` untouched; nothing committed or pushed.
