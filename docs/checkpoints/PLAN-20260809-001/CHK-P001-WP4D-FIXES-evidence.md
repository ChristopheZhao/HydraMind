# CHK-P001-WP4D-FIXES — Evidence (executor)

- Plan: `PLAN-20260809-001`
- Slice: WP4d — four pre-integration fixes (contract `dev-notes/plans/PLAN-20260809-001-WP4-contract.md` §2 WP4d items 1–5; audit `dev-notes/research/PLAN-20260809-001-mechanism-audit-20261002.md` §2 R5/R8, §5 G-03, §7; acceptance v3 gaps G-02/G-03 `CHK-P001-ACCEPT-v3-review.json`)
- HEAD: `d79937a`; worktree / branch: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` / `codex/plan-20260809-001-wp0r` (WP4a + WP4b + WP4c + WP4d uncommitted; nothing staged, committed or pushed)
- Interpreter: `PYTHONPATH=<worktree>/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python -m pytest ... -p no:cacheprovider` (3.11.13)
- Baseline at WP4c (re-captured by the executor before any WP4d edit, per-id list in the scratchpad): full suite **1472 passed / 0 failed**
- Date: 2026-10-02

"Before" line numbers refer to the WP4c working tree the executor read before editing; "after" to the WP4d working tree.

## 1. Fix 1 — R8: the hub can name committed message ids

| File | Before | After |
|---|---|---|
| `orchestration/builtin_prompts/orchestrator.py` | :13-22 template asked for `"context_refs": ["<committed message id>"]`; the hub never saw an id | :13-17 `MESSAGE_ID_HEADER_TEMPLATE = "[message id: {message_id}]"` (the one statement of the header format); :20-30 template says every committed message it reads starts with that header and `context_refs` may name only ids shown in those headers; `render_orchestrator_instructions` fills `header_example` (:41-45) |
| `orchestration/collaboration_interaction.py` | :112-119 `harness_message_from_interaction` (name + content only) was the only renderer | :113-120 unchanged for sub-agents and declared members; :123-137 new `orchestrator_seed_message(message)` renders `f"{header}\n{message.content}"` with `header = MESSAGE_ID_HEADER_TEMPLATE.format(message_id=message.id)` |
| `orchestration/collaboration_runtime.py` | :176-180 every actor's seed rendered through `harness_message_from_interaction` | :169-170 `render = orchestrator_seed_message if is_orchestrator_turn else harness_message_from_interaction`; :181-183 seeds rendered through `render`; class docstring :67-70 states the rule |

**Id header format**: first line `[message id: msg-<interaction id>-<turn index>-<sender>]`, newline, the committed content verbatim. The id is `MessageFact.id`, which is Control's `durable_message_id(interaction_id, turn_index, sender)` on both the live path (`record_message`) and the resume path (`protocol_facts`); no second id scheme is introduced. Only the orchestrator's seed carries headers; sub-agent and declared-recipe seeds are unchanged (bare content), so a relayed `context_refs` original reaches the sub-agent verbatim. `harness/` untouched (`Message` type unchanged).

Positive proof (production entry): `test_three_decision_trajectory_matches_the_durable_sequence` now scripts the hub's second line as a function of its own seed (`seen_message_id(messages, WORKER_A)` parses the header) and asserts the relayed ref equals `durable_message_id(interaction, 1, worker_a)`, that Control committed it (`interaction.messages[2]`), and that B's seed contains A's return verbatim. Negative control kept: `test_relay_of_an_uncommitted_ref_is_rejected_with_zero_worker_effects`.

## 2. Fix 2 — R5: autonomous sub-agent seeds do not leak the parent prompt

| File | Before | After |
|---|---|---|
| `orchestration/collaboration_member.py` | :63 `seed_messages=(*seed_messages, *request.messages)` for EVERY actor | :63-65 `seed_messages=member_seed_messages(team=, member=, request=, seed_messages=)`; :115-132 new `member_seed_messages` |

**Seed composition rule per (orchestration, actor)** (the only statement is `member_seed_messages`):

| Orchestration | Actor | Seed |
|---|---|---|
| autonomous | sub-agent (roster member) | exactly the runtime's relay: the orchestrator message carrying the admitting `assign` + its `context_refs` originals, in listed order — nothing of `request.messages` |
| autonomous | orchestrator (`ORCHESTRATOR_ACTOR_ID`) | every committed message (under id headers, fix 1) + `request.messages` (node task: upstream outputs + memory) — order as before: committed messages, then the node task |
| declared BROADCAST | member | `()` + `request.messages` (as before) |
| declared PIPELINE | member | predecessors' messages + `request.messages` (as before) |

Strengthened assertions: `plan001_wp0r_support.py` now records EVERY message (role, sender, content) per model effect (`EffectRecord.messages`, `EffectLog.messages_seen_by`) alongside the ASSISTANT-only `peer_messages`. R-06 (`test_r06_delegate_does_not_read_peer_worker_output`, `test_r06_control_hub_workers_see_no_peer_output`) and the wp2b three-decision test assert the FULL seed set for each worker (`[("assistant", orchestrator, <assign>)]` and nothing else — no USER message) and that the hub's seed is exactly the header-rendered committed messages followed by the node task, which is the same non-empty USER message in every hub episode and absent from every worker episode. Unit rule test: `test_collaboration_member.py::test_autonomous_sub_agent_seed_is_the_relay_alone_and_the_hub_keeps_the_node_task`.

## 3. Fix 3 — G-02: `interaction_kind` derived, not trusted

| File | Before | After |
|---|---|---|
| `control/interaction_result_binding.py` | :22-42 `admitted_team_spec(session, *, node_key, interaction_kind)` returned `None` whenever the caller's label was not `"team"` (:36) | :22-39 `admitted_team_spec(session, *, node_key)` — the kind argument is dropped; :42-49 new `admitted_interaction_kind(team) -> "team" if team is not None else "subagent"`; :102 `validate_interaction_result_binding` calls it without a label |
| `control/session_durable_interactions.py` | `start_durable_interaction` stored the caller label; `_admitted_team_for` / `_admitted_team` passed the label through | :140-153 derives `derived_kind = admitted_interaction_kind(team)` from the admitted node and raises `DurableInteractionConflictError("child execution admission conflict: interaction kind label 'x' conflicts with the admitted node, which fixes 'y'")` BEFORE the aggregate is created (zero writes); :395-409 `_admitted_team_for(session, *, node_key)` / `_admitted_team(session, interaction)` ignore any label; module docstring :20-25 |

**Kind-derivation rule**: `team` iff the admitted node's config has `execution_mode == "team"` and a `mas_team` dict (strictly re-validated as `TeamSpec`); otherwise `subagent` (`execution_mode == "subagent"` and plain/direct nodes alike, since `DurableInteractionKind` has only these two values). The caller's label is cross-checked at the FIRST admission (and against the stored kind on every later admission by the existing `_assert_interaction_binding`). `session_service.py` / `control_plane.py` unchanged (the label still passes through for the cross-check).

Tests: `test_interaction_kind_is_derived_from_the_admitted_node_never_from_the_label` (the v3 probe: autonomous node, worker, turn 0, `interaction_kind="subagent"`, no team labels → rejected before any effect, no interaction started, snapshot unchanged; the true label still admits only the orchestrator and the stored kind is `team`); `test_team_label_on_a_subagent_node_is_rejected_before_any_effect` (mirror: a `subagent` node labelled as a pipeline team is rejected with zero writes, then admitted under its own kind).

Consequence for fixtures: tests that admitted or started a `"team"` interaction on a plain node now need a team node whose `mas_team` the labels restate (premise migration, assertions preserved): `test_child_execution_commit.py` (`_TEAM_NODE_CONFIG`, 12 ids), `test_child_execution_admission.py` (7 ids), `test_interaction_turn_lease.py` (2), `test_sqlite_session_store.py` (`_team_blueprint`, 1), `test_negative_acceptance.py` (`_team_node_workflow`, case d), `test_durable_interaction.py::test_team_result_cannot_complete_without_gated_child_facts`, `test_s4_owner_boundary_red.py` (3 ids now pass `team=_team()` to `_make_control`).

## 4. Fix 4 — G-03: declared recipes gated at admission

| File | Before | After |
|---|---|---|
| `control/session_durable_interactions.py` | :669-684 `_assert_coordination_facts` + `_assert_enabled` ran only `if team is not None and _autonomous(team)` | :685-700 for every admitted team with a non-COMPLETED target position: `_assert_coordination_facts` only `if _autonomous(team)` (nothing to re-bind for declared recipes), `_assert_enabled` unconditional; :545-549 `_assert_enabled` gains declared-recipe error text `the declared <topology> recipe enables <ids or nobody> at turn <expected>, not '<actor>' at turn <n>` |
| `control/interaction_result_binding.py` | :126-130 dead clause `team.protocol.orchestration != "autonomous" and len(interaction.turns) != len(team.members)` | deleted (:129-131 now go straight from the typed-aggregation check to `outcome_source`) |
| `tests/contract/test_protocol_semantics_invariants.py` | 6 arithmetic patterns | :94-96 adds `len(turns) != len(members)` → `r"len\([^()]*turns[^()]*\)\s*!=\s*len\([^()]*members[^()]*\)"` (0 hits in control/ + orchestration/); :411-429 `test_control_admits_nobody_under_any_recipe_when_protocol_semantics_enables_nobody` now parametrized over the three executed recipes; :432-451 new `test_control_admission_asks_protocol_semantics_once_for_every_recipe` (spy on `session_durable_interactions.enabled_slots`: exactly one call per admission with the admitted protocol, the declared roster and empty facts — declared BROADCAST / PIPELINE included) |

Probe tests (Control level, zero writes beyond the interaction start — snapshot equality): `test_declared_broadcast_rejects_the_reserved_orchestrator_id_before_any_effect`, `test_declared_broadcast_rejects_a_member_acting_twice_before_any_effect`, `test_declared_pipeline_rejects_the_second_member_before_the_first` (also refuses the enabled member at a wrong store position). Each ends with the legitimate admission as the positive control.

## 4b. Item 5 (owner, 2026-10-02) — admission conflict at the first claim propagates unmasked

| File | Before | After |
|---|---|---|
| `orchestration/collaboration_team.py` | :238-243 the failure path always called `fail_interaction`; when Control had rejected the FIRST claim inside `start_durable_interaction` (G-01 label conflict, now also G-02 kind conflict) no aggregate existed and `_require` raised `KeyError("... not started ...")`, masking the `DurableInteractionConflictError` | :238-249 `fail_interaction` is wrapped in `try/except KeyError: pass` with the rationale: nothing durable exists to mark FAILED and the conflict error (re-raised unchanged by the following `raise`) is the truth. Chosen over a recorder/service change because it is the smallest in-whitelist fix (`fail_interaction` raises `KeyError` only through `_require`) |

Test: `tests/orchestration/test_s4_owner_boundary_red.py::test_admission_conflict_at_the_first_claim_propagates_unmasked` — production path (`CollaborationExecutor.invoke_team` → `NativeTeamExecutor` → Control admission) on a plain node with the executor's `interaction_kind="team"` label: the raised error matches `interaction kind label 'team' conflicts`, is not a `KeyError` and carries no `KeyError` context, and `session.durable_interactions == {}`. Before the fix the same run raised `KeyError` (observed on the three s4 ids before their fixture migration).

## 5. Test ledger (every changed id)

### 5.1 New ids (+14 collected; −1 replaced ⇒ net +13)

| File | Id |
|---|---|
| `tests/control/test_plan001_coordination_decision.py` | `test_interaction_kind_is_derived_from_the_admitted_node_never_from_the_label`, `test_team_label_on_a_subagent_node_is_rejected_before_any_effect`, `test_declared_broadcast_rejects_the_reserved_orchestrator_id_before_any_effect`, `test_declared_broadcast_rejects_a_member_acting_twice_before_any_effect`, `test_declared_pipeline_rejects_the_second_member_before_the_first` |
| `tests/contract/test_protocol_semantics_invariants.py` | `test_control_admission_asks_protocol_semantics_once_for_every_recipe[team/broadcast|team/pipeline|team/autonomous]`; `test_control_admits_nobody_under_any_recipe_when_protocol_semantics_enables_nobody[team/broadcast|team/pipeline|team/autonomous]` (replaces the single-recipe `test_control_admits_no_adaptive_actor_when_protocol_semantics_enables_nobody`, −1) |
| `tests/orchestration/test_collaboration_runtime.py` | `test_orchestrator_seed_shows_control_message_ids_and_the_prompt_names_them` |
| `tests/orchestration/test_collaboration_member.py` | `test_autonomous_sub_agent_seed_is_the_relay_alone_and_the_hub_keeps_the_node_task` |
| `tests/orchestration/test_s4_owner_boundary_red.py` | `test_admission_conflict_at_the_first_claim_propagates_unmasked` (item 5) |

### 5.2 Strengthened (same id, more assertions)

| Id | Added |
|---|---|
| wp2b `test_three_decision_trajectory_matches_the_durable_sequence[team/autonomous]` | hub relays the id read from its own seed; full seed sets for A, B and the hub (role + sender + content; node task present in every hub episode, absent from workers) |
| RED `test_r06_delegate_does_not_read_peer_worker_output` | B's FULL seed is `[("assistant", orchestrator, assign(B))]` |
| RED `test_r06_control_hub_workers_see_no_peer_output` | FULL seeds of A and B; hub seed carries the node task (USER) identically in every episode |
| `test_collaboration_runtime.py::test_autonomous_runtime_follows_recorded_decisions_not_member_order` | hub seeds asserted with header ids (`_hub_view`) and the last hub seed's header lines |
| `test_collaboration.py::test_orchestrator_routes_sub_agents_and_summary_aggregation_reduces` | hub seeds asserted as (sender, header id, parsed body) with `durable_message_id` ids |

### 5.3 Migrated (premise changed, assertion preserved)

| Id(s) | Change |
|---|---|
| RED `test_r04_subset_selection_returns_to_coordinator` | "who saw A's output" matched by content substring (the hub reads it under its header) |
| `test_agent.py::test_expired_turn_lease_becomes_resumable_through_run_session` | the pre-existing crashed-attempt interaction on the plain `plan` node is started as `interaction_kind="subagent"` with no team labels (G-02); lease recovery assertions unchanged |
| `test_child_execution_commit.py` (12), `test_child_execution_admission.py` (7), `test_interaction_turn_lease.py` (2), `test_sqlite_session_store.py::test_sqlite_session_store_persists_runtime_session`, `test_negative_acceptance.py::test_negative_d_crash_resumes_from_durable_state`, `test_durable_interaction.py::test_team_result_cannot_complete_without_gated_child_facts`, `test_s4_owner_boundary_red.py` (3) | team node fixtures (G-02) |

Support (`plan001_wp0r_support.py`): `EffectRecord.messages`, `EffectLog.messages_seen_by`, `ScriptLine = str | Callable[[list[Message]], str]` (a scripted line may be a function of the seed), `header_message_id`, `seen_message_id`. `tests/control/test_plan001_coordination_decision.py::admit` gains `interaction_kind=` and `team_labels=` parameters (defaults unchanged).

Deleted ids: 0 (one renamed/parametrized, see 5.1).

## 6. Commands and counts

| Command | Result |
|---|---|
| RED `tests/orchestration/test_plan001_wp0r_red.py` (plain) | 27 passed |
| RED `--runxfail` | 27 passed |
| coordination decision + wp2b ownership + invariants + collaboration runtime/member/collaboration + `tests/control` + plan002 outcome truth + acceptance + s4 owner boundary | 412 passed / 0 failed |
| full suite (`pytest tests -p no:cacheprovider -rA`) | **1485 passed / 0 failed** (after item 5; 1484 before it) |
| after item 5: s4 owner boundary module 11 passed; RED 27/27 plain and `--runxfail`; coordination module 64 passed; ruff / mypy --strict / diff-check clean | — |
| `ruff check src tests --no-cache` | All checks passed |
| `mypy --strict src` | Success: no issues found in 150 source files |
| `git diff --check` | clean |

Full-suite per-id delta vs the 1472-id WP4c baseline (sorted `-rA` id lists, `comm`): 1472 → 1485 = **+13 net**; 14 ids added (§5.1), 1 id removed (`test_control_admits_no_adaptive_actor_when_protocol_semantics_enables_nobody`, replaced by its 3-recipe parametrization), 0 ids changed status; every baseline id that still exists PASSED before and after. One migrated id failed in the first full run and was fixed before this final run: `test_agent.py::test_expired_turn_lease_becomes_resumable_through_run_session` (§5.3).

## 7. Net src delta

`git diff --numstat HEAD -- src` (WP4a+b+c+d vs HEAD): +830 / −1772 (WP4c state before WP4d: +768 / −1770) ⇒ WP4d net ≈ **+62 / −2** on tracked files, plus ≈ +15 lines in the untracked `builtin_prompts/orchestrator.py` (header template, prompt sentence, `__all__`). Files: `collaboration_interaction.py` (+16), `collaboration_runtime.py` (+6/−4), `collaboration_member.py` (+22/−1), `interaction_result_binding.py` (+12/−12), `session_durable_interactions.py` (+28/−14), `collaboration_team.py` (+11/−5, item 5).

Not touched: `harness/`, `gating/`, `memory/`, `planning*`, `agent*.py`, `agent_invocation.py`, `agent_execution.py`, `session_service.py`, `control_plane.py`, `interaction_state.py`, `mas/`, memory projector, wire payload binding, child gate policy, planner.

## 8. Observations (out of WP4d scope, recorded for the next plan)

- (Resolved as item 5, §4b.) When admission was rejected inside `start_durable_interaction` on the production path, the executor's failure handler raised `KeyError` from `fail_interaction` on a never-started interaction, masking the `DurableInteractionConflictError`.
- `_assert_enabled`'s autonomous error texts are unchanged; the declared branch is the only new wording.
