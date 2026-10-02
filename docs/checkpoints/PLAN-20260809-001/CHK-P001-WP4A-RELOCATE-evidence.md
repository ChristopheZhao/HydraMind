# CHK-P001-WP4A-RELOCATE — Evidence (executor)

- Plan: `PLAN-20260809-001`
- Slice: WP4a — protocol-semantics relocation, behavior preserved (contract `dev-notes/plans/PLAN-20260809-001-WP4-contract.md` §2 WP4a items 1–8, §4 WP4a done signals, §5 stop-rules S1–S4; rulings C1–C9 / D1–D5 in `dev-notes/research/PLAN-20260809-001-relocation-discussion-card.md`)
- HEAD: `d79937a` (`docs(checkpoint): record PLAN-001 WP0R..WP2b executor evidence and acceptance artifacts`)
- Worktree / branch: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` / `codex/plan-20260809-001-wp0r` (WP4a uncommitted; nothing staged, committed or pushed)
- Interpreter: `PYTHONPATH=<worktree>/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python` (Python 3.11.13; `hydramind.__file__` verified as `<worktree>/src/hydramind/__init__.py`)
- Baseline at HEAD: full suite 1545 passed / 0 failed
- WP4b (retire `coordinator_id`, orchestrator as decision producer, mode annotation, COLLECT removal, doc rewrites) NOT started; the coordinator-member recipe keeps working.
- Executors: two sessions (the first was cut off by a session limit after the src side and ~15 mechanical test rewrites; this session verified the src side, closed the gaps listed in §9, finished the tests, and wrote this file).
- Date: 2026-09-26

## 1. Module API — `hydramind.mas.protocol_semantics` (new, 286 lines)

Facts view (frozen `NamedTuple`s, store-neutral; `turn_index` is a store sequence number the protocol never does arithmetic on):

| Type | Fields |
|---|---|
| `TurnFact` | `turn_index, agent_id, status, outcome_digest` |
| `MessageFact` | `id, sender, turn_index, content` |
| `DecisionFact` | `producer_turn_index, producer_agent_id, kind, target, context_refs, digest` |
| `ProtocolFacts` | `turns, messages, decisions` (tuples, store order) |
| `COMPLETED` | `"completed"` — status value of a turn that counts as acted |

Functions (inputs: admitted `CollaborationProtocol`, declared member ids `tuple[str, ...]`, `ProtocolFacts`, plain values; never `DurableInteraction` / `SessionService` / `RuntimeSession`):

| Function | Semantics |
|---|---|
| `enabled_slots(protocol, members, facts) -> frozenset[str]` | Who may act next. COORDINATOR: coordinator until it assigns, the target until its answer is committed, coordinator again, nobody after `conclude` (raises `ValueError` when a recorded assign names a non-member). PIPELINE: singleton — first declared member that has not acted. BROADCAST / VOTE: every member that has not acted (multi-element, ruling D2). |
| `reply_target(protocol, facts, turn_index, agent_id) -> str \| None` | The message id the turn answers. COORDINATOR member turn: the producer message of the latest recorded `assign` that precedes it, names it and was not already answered by an earlier COMPLETED turn of that member; coordinator turns and declared recipes: `None`. |
| `admissible_decision(protocol, members, facts, producer_agent_id, decision) -> tuple[str, ...]` | Semantic violations (empty = admissible): producer must be the coordinator of an adaptive recipe; not already concluded; an `assign` carries an instruction, names a declared member other than the coordinator, and relays only committed messages of this interaction. Binding of the decision to content (parse, digest) stays with the caller. |
| `is_complete(protocol, members, facts) -> bool` | COORDINATOR: latest decision is a `conclude`, no turn follows it, nothing enabled. Declared recipes: every declared member acted. |
| `outcome_source(protocol, members, facts) -> tuple[MessageFact, ...]` | The committed messages the typed outcome is computed from: VOTE → members' ballots in turn order; COORDINATOR_SUMMARY → the coordinator message carrying the latest `conclude` (exactly one when it exists); COLLECT → `()`. The tally stays in `mas/protocol_outcomes.py` (untouched). |

Consumption (private `_consumed`): an `assign` is consumed when its target has a COMPLETED turn whose derived `reply_target` is the assign's producer message — never a turn-index offset (ruling D1).

`hydramind.mas.coordination_decision` (new, 159 lines): `CoordinationAssignment`, `CoordinationConclusion`, `CoordinationDecision`, `CoordinationDecisionKind`, `COORDINATION_ASSIGNMENT_KEY`, `COORDINATION_CONCLUDE_KEY`, `parse_coordination_decision`, `canonical_coordination_decision`, `coordination_decision_digest` — moved verbatim from `control/interaction_state.py`; `control/interaction_state.py` re-exports them so the durable-fact API is unchanged. Neither module is exported from `mas/__init__.py` (not needed).

## 2. Items 1–8 — files / lines, before → after

| # | Item | Before (HEAD `d79937a`) | After |
|---|---|---|---|
| 1 | Pure module | `kernel/contracts.py` (149 lines: `Interaction`/`Turn`/`Message` value types + enums), `kernel/scheduler.py` (179 lines: `SchedulingStrategy`, `Broadcast/Pipeline/Vote/CoordinatorStrategy`, `select_strategy` dispatch table), `kernel/__init__.py` (40) | `mas/protocol_semantics.py` §1: five functions, one `match` each, no Strategy classes, no dispatch registry (S1); returns `frozenset`/`bool`/`tuple`/`str \| None` (S2); reads only decisions, turns, messages of the facts view — no counts, clocks, budgets (S4) |
| 2 | Parser / digest | `control/interaction_state.py:244-380` (`# --- typed coordination decision` block) | `mas/coordination_decision.py:27-150`; `control/interaction_state.py:53-63` re-imports; `orchestration/coordination_projection.py` now imports the parser from mas and keeps only `project_coordination_decision_from_outcome` (`project_coordination_decision`, `coordinator_conclusion_summary` deleted) |
| 3 | `context_refs` on the fact (D4) | `DurableCoordinationDecision` had 9 fields; runtime re-parsed the producer message to recover refs (`collaboration_runtime.py:181-201` at HEAD) | `control/interaction_state.py:189` `context_refs: tuple[str, ...] = ()` — the ONLY new field (S2 exception); written in `session_durable_interactions.py:_coordination_fact` (`:561-612`), re-bound in `_assert_coordination_facts` (`:473-483`, rejects a stored fact whose refs diverge from the re-parsed content); read by the runtime from `DecisionFact.context_refs` (`collaboration_runtime.py:169-205`) — no content re-parse remains in the runtime (`parse_coordination_decision` is called there only to mirror the coordinator's own new decision, `:216-233`) |
| 4 | Kernel deleted; enums moved; snapshot | `src/hydramind/kernel/` (368 lines) | directory gone (`ls src/hydramind/kernel` → no such file); `MessageRole`/`TurnStatus`/`InteractionStatus` now `StrEnum`s in `control/interaction_state.py:77-102`; `tests/contract/public_api_snapshot.json` drops the `hydramind.kernel` entry (13 names), `hydramind.mas` entry unchanged; `tests/kernel/` deleted (30 ids, §4); `test_kernel_boundaries.py` DEV-26 replaced by `tests/contract/test_protocol_semantics_invariants.py` (§5); `COLLABORATION_TEAM_RUNTIME_FORBIDDEN_NAMES` in `tests/contract/test_architecture_invariants.py:488-504` now forbids the mas facts types and the five functions in `collaboration_team.py` instead of the kernel names |
| 5 | Control | `session_durable_interactions.py:366` `_adaptive_coordinator`, `:466` `_assign_consumed` (`producer_turn_index + 1`), `:480` `_reply_target` (`producer_turn_index + 1 == turn.turn_index`), `:507` `_assert_adaptive_actor_admissible` (`+1`/`+2` branches), `:546` `_coordination_fact` semantic half (concluded / self-assign / non-member / refs checks), `:986` completion with static/adaptive branches; `interaction_result_binding.py:43` `is_adaptive_coordinator_interaction`, `:52` `adaptive_coordinator_id`, COORDINATOR_SUMMARY source by message-id reconstruction | `:383-404` `_admitted_team_for` / `_admitted_team` / `_adaptive` (recipe from `admitted_team_spec`); `:407-417` `_derived_reply_target` = `reply_target(...)`; `:420-510` `_assert_coordination_facts` (kept: R-08 integrity; the consumed-return re-check now walks every COMPLETED turn whose `reply_target` is non-`None`, `:484-510`); `:513-558` `_assert_enabled` = `enabled_slots(...)` + membership test + one storage rule (`expected_index = turn_index if reclaim else 1 + max(committed)`), error text reads facts only (`max(..., key=producer_turn_index)`, no `[-1]`); `:561-612` `_coordination_fact` binding half kept, semantic half = `admissible_decision(...)`; `:985-1050` completion = `is_complete(...)` with the two pre-existing error strings chosen by `_adaptive(team)`; `interaction_result_binding.py:26-71` `admitted_team_spec(session, *, node_key, interaction_kind)`, `team_member_ids`, `assert_interaction_matches_team`; `:124-168` outcome from `outcome_source(...)`. Kept unchanged: identity/id derivation, lease, idempotent replay, atomic write, digest binding |
| 6 | G-01 | recipe read from `interaction.topology` label (`is_adaptive_coordinator_interaction`); metadata cross-check only at completion (`validate_interaction_result_binding`) | `start_durable_interaction` (`session_durable_interactions.py:138-154`) cross-checks the caller's `team_id/protocol_mode/topology/member_ids/workspace_id` against the admitted team at the FIRST admission (`DurableInteractionConflictError("child execution admission conflict: interaction metadata conflicts with the admitted team")`); later admissions compare against the stored labels (`_assert_interaction_binding`, unchanged); admission and completion take the protocol from `_admitted_team(...)` — no `interaction.topology` read decides a recipe anywhere in `control/` (remaining reads at `interaction_result_binding.py:67,92,108` are the cross-check inputs). Probe test §6 |
| 7 | Orchestration | `collaboration_runtime.py:49` `RecordedDecision`, `:267` `_next_adaptive_turn`, `:291` `_assign_consumed` (`producer_turn_index + 1`), `:300` `_admitting_assign` (`+ 1 != turn.index`), `:315` `_worker_visible_messages`, kernel `Interaction` mirror + `select_strategy`; `collaboration_interaction.py:172` `aggregate_results`, `:184` `coordinator_summary_outcome` (results-dict "last coordinator result"), `:233` `vote_aggregation` | runtime holds a `ProtocolFacts` mirror (`:73-90`, `:207-247`); `next_turn` (`:143-167`) calls `enabled_slots` ONCE per step and resolves a multi-element set by declared order (`next(member for member in self._members if member in enabled)`, D2); worker visibility is the private `_visible_messages` (`:169-205`, D3) reading `assign` id via `reply_target` and refs from `DecisionFact.context_refs`; `seed_from_durable` (`:92-120`) filters `protocol_facts(interaction)` to COMPLETED turns; `collaboration_interaction.py:181-215` `team_typed_outcome(team, facts)` over `outcome_source(...)`, wire `aggregation` = the typed outcome's payload (`:152-178`, one source, C4); `collaboration_team.py:235-240` computes the typed outcome once from `runtime.facts` and passes it to `team_invocation_result` |
| 8 | Invariant tests | `tests/kernel/test_kernel_boundaries.py` (2 tests) | `tests/contract/test_protocol_semantics_invariants.py` (11 functions, 20 ids) — §5 |

Not touched: `harness/`, `gating/`, `planning*`, `agent.py`, `goal_agent.py`, PLAN-002 provider/retry, PLAN-003 profile binding, `mas/protocol_outcomes.py`, `mas/__init__.py`, `mas/contracts.py`, `mas/capability.py`, `docs/architecture/*` (WP4b). `git diff --stat -- src` lists exactly 13 tracked files: 6 `control/`, 3 deleted `kernel/`, 4 `orchestration/`; plus the 2 untracked `mas/` modules.

## 3. Deletion ledger (src)

| Deleted | Replaced by |
|---|---|
| `kernel/contracts.py` `Interaction`, `Turn`, `Message` (pydantic value types + `_validate_consistency`) | `ProtocolFacts` / `TurnFact` / `MessageFact` / `DecisionFact` (frozen NamedTuples); durable consistency stays Control's (`_assert_coordination_facts`, `_assert_committed_turn_reusable`) |
| `kernel/contracts.py` `MessageRole`, `TurnStatus`, `InteractionStatus` | moved to `control/interaction_state.py:77-102` (values unchanged) |
| `kernel/scheduler.py` `SchedulingStrategy`, `BroadcastStrategy`, `PipelineStrategy`, `VoteStrategy`, `CoordinatorStrategy`, `select_strategy`, `select_next_turn`, `_STRATEGIES` | `enabled_slots` (one `match`), visibility → `_visible_messages` (orchestration-private) |
| `control/interaction_state.py` parser block + `DurableInteraction.latest_decision()` | `mas/coordination_decision.py`; `latest_decision` has no caller (the facts view carries the decisions; error text uses `max(..., key=producer_turn_index)`) |
| `control/session_durable_interactions.py` `_adaptive_coordinator`, `_assign_consumed`, `_reply_target`, `_assert_adaptive_actor_admissible`, semantic half of `_coordination_fact`, static/adaptive completion branches | `_admitted_team*`, `_adaptive`, `_derived_reply_target`, `_assert_enabled`, `admissible_decision(...)`, `is_complete(...)` |
| `control/interaction_result_binding.py` `is_adaptive_coordinator_interaction`, `adaptive_coordinator_id`, COORDINATOR_SUMMARY message-id reconstruction | `admitted_team_spec(node_key, interaction_kind)`, `team_member_ids`, `assert_interaction_matches_team`, `outcome_source(...)` |
| `orchestration/collaboration_runtime.py` `RecordedDecision`, `_next_adaptive_turn`, `_assign_consumed`, `_admitting_assign`, `_worker_visible_messages`, kernel mirror, `_turn` on `NativeTeamScheduledTurn` | `DecisionFact`, `next_turn` via `enabled_slots`, `_visible_messages`, `turn_index` on `NativeTeamScheduledTurn`, `facts` property |
| `orchestration/collaboration_interaction.py` `aggregate_results`, `coordinator_summary_outcome`, `vote_aggregation` | `team_typed_outcome(team, facts)` + `protocol_outcome.as_payload()` |
| `orchestration/coordination_projection.py` `project_coordination_decision`, `coordinator_conclusion_summary`, re-exports | `parse_coordination_decision` from mas; `__all__ = ["DecisionProjection", "project_coordination_decision_from_outcome"]` |

## 4. Existing-test ledger (every changed id, with WHY)

Import-path rewrites only (`hydramind.kernel.contracts` → `hydramind.control.interaction_state`; ids and assertions unchanged; import blocks re-sorted by `ruff --fix` I001): `tests/acceptance/test_negative_acceptance.py`, `tests/contract/test_event_detail_schema.py`, `tests/contract/test_plan002_outcome_truth.py`, `tests/control/test_child_execution_admission.py`, `tests/control/test_child_execution_commit.py`, `tests/control/test_interaction_turn_lease.py`, `tests/control/test_sqlite_session_store.py`, `tests/orchestration/test_agent.py`, `tests/orchestration/test_interaction_resume.py`, `tests/orchestration/test_plan001_wp0r_red.py` (32/32 plain and `--runxfail`, assertions untouched), `tests/orchestration/test_s4_owner_boundary_red.py`.

| File | Test(s) | Change | Kind / why |
|---|---|---|---|
| `tests/kernel/test_kernel_boundaries.py` | `test_kernel_package_has_no_forbidden_imports`, `test_kernel_is_wired_into_team_execution` (DEV-26) | deleted (2 ids) | replaced by §5 (a) over the whole `mas` package and (b) positive half (`REQUIRED_PROTOCOL_SEMANTICS_CALLS`): native team execution is wired to `mas.protocol_semantics`, the DEV-26 successor; justification in the new module's docstring |
| `tests/kernel/test_kernel_contracts.py` | 8 ids | deleted | tested the deleted kernel value types |
| `tests/kernel/test_kernel_scheduler.py` | 17 functions = 20 ids (`…never_takes_its_next_actor_from_the_scheduler` ×3, `…fails_closed_for_unsupported_combo` ×2) | deleted | tested the deleted strategies / dispatch table; their behavioral content (declared order, single-act, PIPELINE accumulation, BROADCAST independence, coordinator recipe never scheduler-driven, DEBATE/DELEGATION not executed) is covered by `test_collaboration_runtime.py`, `test_collaboration.py`, `test_plan001_wp0r_red.py`, `mas/test_capability.py` and §5 (d) |
| `tests/contract/public_api_snapshot.json` | `test_public_api_exports_match_snapshot` | `hydramind.kernel` entry removed | intended API break (C1, owner-accepted) |
| `tests/contract/test_architecture_invariants.py` | `COLLABORATION_TEAM_RUNTIME_FORBIDDEN_NAMES` | kernel names → mas facts types + five functions + `harness_message_from_interaction`, `team_turn_detail` | forbidden-name list follows the relocation: `collaboration_team.py` must still not resolve enablement/edges/completion/outcome itself |
| `tests/control/test_plan001_coordination_decision.py` | `test_coordinator_turn_and_decision_are_one_write`, `test_context_refs_must_name_committed_messages_of_this_interaction` | `.latest_decision()` → `.decisions[-1]` | API rewrite (method deleted; same fact) |
| same | `test_worker_message_replies_to_the_assign_that_admitted_it` | pinned field set gains `context_refs` | semantic: the one field D4 adds (owner-accepted) |
| same | `admit(...)` helper | `topology: str \| None = None` override | needed by the G-01 probe; default behavior unchanged |
| same | new `test_worker_admission_under_a_foreign_topology_label_is_rejected_before_any_effect` | added (55 → 56) | G-01, §6 |
| `tests/orchestration/test_plan001_wp2b_ownership.py` | `scheduler_untouched` fixture → `enablement_resolved`; `test_resume_after_assign_commit…`, `…worker_commit…`, `…conclude_commits_completion…` | fixture records every `collaboration_runtime.enabled_slots` result; `.clear()` after `recover_after_crash()`; asserts the resume's enabled sets are exactly `[{B},{C},∅]`, `[{C},∅]`, `[∅]` | semantic replacement: the deleted `CoordinatorStrategy.next_turn` counter (0 calls) is replaced by the stronger "each resume step is exactly one `enabled_slots` singleton" (ids unchanged; 10/10) |
| `tests/orchestration/test_collaboration_runtime.py` | `test_coordinator_runtime_follows_recorded_decisions_not_member_order`, `test_worker_seed_relays_context_refs_verbatim_in_listed_order` | `RecordedDecision(...)` → `DecisionFact(...)` built by `_fact()` (adds `producer_agent_id`, `digest`) | API rewrite; asserts more (digest, refs on the fact) |
| same | `test_worker_message_mirrors_the_return_edge_to_its_assign` | `runtime._interaction.messages[*].in_reply_to` → `reply_target(protocol, runtime.facts, …)` per message | semantic replacement: the runtime no longer stores a mirrored edge; the edge is the derived function Control uses (same expected triples) |
| `tests/control/test_durable_interaction.py` | module docstring, `test_kernel_interaction_stays_ephemeral_and_log_is_projection` docstring/comment | wording: "kernel Interaction" → "runtime's in-memory facts view" | wording only; id kept to preserve the baseline |
| `tests/orchestration/test_collaboration.py` `:513`, `tests/mas/test_capability.py` `:244` | comments | "kernel scheduler"/"kernel seam" → protocol semantics / interaction seam | wording only |

Left as-is: `tests/contract/test_architecture_invariants.py:1368,1394` quote ADR-0007's "kernel/scheduling-MODEL" wording — that ADR text is rewritten in WP4b.

## 5. Invariant tests — `tests/contract/test_protocol_semantics_invariants.py` (20 ids, all pass)

| Invariant | Test(s) | Mechanism |
|---|---|---|
| (a) `mas` imports no layer | `test_mas_package_imports_no_control_orchestration_harness_or_runtime` | AST over `src/hydramind/mas/**/*.py`; forbidden prefixes `hydramind.control/harness/runtime/orchestration/queue`, `anthropic`, `openai`, `claude_agent_sdk` |
| (b) no protocol arithmetic | `test_control_and_orchestration_carry_no_protocol_arithmetic` | regex over `control/**` and `orchestration/**`: `producer_turn_index + N`, `turn_index +/- N`, `decisions[-1]`, `latest_decision`, `acted_agent_ids`, `select_strategy`/`SchedulingStrategy`/`hydramind.kernel` |
| (b) only calls into mas | `test_control_and_orchestration_reach_semantics_only_through_protocol_semantics` | `session_durable_interactions.py` imports `admissible_decision, enabled_slots, is_complete, reply_target`; `interaction_result_binding.py` and `collaboration_interaction.py` import `outcome_source`; `collaboration_runtime.py` imports `enabled_slots, reply_target` (DEV-26 successor) |
| (c) pure | `test_protocol_semantics_functions_accept_only_neutral_inputs` (annotations ∈ {`CollaborationProtocol`, `CoordinationDecision`, `ProtocolFacts`, `int`, `str`, `tuple[str, ...]`}; the five public functions exactly), `test_protocol_semantics_module_reads_no_clock_randomness_or_state` (imports only `__future__`/`typing`/`hydramind.mas.*`; module-level names ⊆ {`COMPLETED`, `__all__`}; no `global`/`nonlocal`), `test_protocol_semantics_functions_are_deterministic_over_equal_facts` (equal-but-distinct facts → equal results for all five; inputs unmutated) |
| (d) four recipes, one source | `test_runtime_resolves_every_step_of_every_recipe_through_protocol_semantics[team/broadcast, team/pipeline, vote/broadcast, team/coordinator]` (one `enabled_slots` call per step, chosen actor ∈ set and first in declared order, final set ∅, `is_complete` true), `test_runtime_schedules_nobody_when_protocol_semantics_enables_nobody[×4]`, `test_control_completes_every_recipe_only_on_protocol_semantics_verdict[×4]` (with `is_complete` stubbed `False` Control refuses completion with zero writes; unstubbed it completes), `test_control_admits_no_adaptive_actor_when_protocol_semantics_enables_nobody`, `test_enabled_sets_are_multi_element_for_declared_recipes_and_singleton_for_pipeline` (D2) |

Note on (d)/Control: Control protocol-gates admission only for the adaptive recipe (as at HEAD); static recipes are gated at completion. WP4a preserves that (no new static admission gate — would be a behavior change).

## 6. G-01 test

`tests/control/test_plan001_coordination_decision.py::test_worker_admission_under_a_foreign_topology_label_is_rejected_before_any_effect`: on the TEAM/COORDINATOR node, `admit(hub, 0, WRITER, topology="broadcast")` raises `RuntimeError` matching `interaction metadata conflicts with the admitted team`; the session snapshot is unchanged and no durable interaction exists (rejected before any effect). The same worker under the true label is still refused (`no coordination decision admits`), and the coordinator is admitted at turn 0 (PENDING, leased). At HEAD the label selected the static rule set and the worker was admitted.

## 7. Commands / exit codes / counts

| Command | Result |
|---|---|
| `pytest tests -q -p no:cacheprovider` (full) | `1536 passed` (exit 0), 72.66s |
| `pytest tests/orchestration/test_plan001_wp0r_red.py` | 32 passed; `--runxfail` 32 passed |
| `pytest tests/control/test_plan001_coordination_decision.py` | 56 passed (55 + G-01) |
| `pytest tests/orchestration/test_plan001_wp2b_ownership.py` | 10 passed |
| `pytest tests/contract/test_protocol_semantics_invariants.py` | 20 passed |
| `pytest tests/orchestration/test_collaboration_runtime.py` | 6 passed |
| `ruff check src tests --no-cache` | All checks passed (exit 0) — after `ruff check tests --fix --select I001` re-sorted 12 test import blocks |
| `mypy --strict src` | Success: no issues found in 149 source files (exit 0) |
| `git diff --check` | clean (exit 0) |
| `ls src/hydramind/kernel` | No such file or directory |

Full-suite delta vs 1545 baseline: −30 (deleted `tests/kernel`: 2 + 8 + 20 ids) + 20 (§5) + 1 (§6) = **1536**; exactly reconciled, 0 failed, no other id added or removed.

## 8. Net line delta (src, vs HEAD)

| Scope | Lines |
|---|---|
| tracked `src` (`git diff --numstat`) | +550 / −1242 = −692 (13 files) |
| untracked `mas/protocol_semantics.py` | +286 |
| untracked `mas/coordination_decision.py` | +159 |
| **net src** | **−247** (≤ 0, S3 satisfied) |
| tests (tracked numstat + new file) | −437 + 426 = −11 |

## 9. This session's closing of gaps left by the first executor

- `session_durable_interactions.py:543` read `interaction.decisions[-1]` for error text → `max(interaction.decisions, key=producer_turn_index)` so invariant (b) has no exemption.
- `tests/orchestration/test_collaboration_runtime.py` still imported the deleted `RecordedDecision` and read `runtime._interaction` (collection error) → rewritten (§4).
- Three `latest_decision()` / field-set assertions and the three wp2b resume assertions (fixture counted the first attempt's steps too) → fixed (§4).
- G-01 probe test, the four-invariant module, stale "kernel" wording, import sorting, this evidence file.

## 10. Not preservable / deviations

- `hydramind.kernel` public API removed (owner-accepted C1); `AdaptiveRecipeError` and `RecordedDecision` gone (no production caller / internal type).
- Control error texts kept their wording ("admits only X at turn N", "consumed; only the coordinator may act at turn N") but N is now the store position (`1 + max(committed)`) rather than `producer + 1/+2` (D1); identical values in every executed trajectory, so no assertion changed.
- `NativeTeamInteractionRuntime` constructor: `seed_turns/seed_messages/seed_decisions` → `facts: ProtocolFacts | None`; `NativeTeamScheduledTurn._turn` → `turn_index`; `team_turn_detail(turn=…)` → `turn_index=…`; `team_invocation_result`/`team_collaboration_payload` take `protocol_outcome` (orchestration-internal signatures).
- Static-recipe admission remains completion-gated only (HEAD behavior), documented in §5.
- N1 VOTE tie deadlock untouched (contract §5).
