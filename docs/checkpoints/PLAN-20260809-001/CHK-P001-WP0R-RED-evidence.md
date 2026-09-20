# CHK-P001-WP0R-RED — Executor evidence (production RED R-01..R-11)

- Plan: `PLAN-20260809-001` / slice `WP0R`
- Contract: `dev-notes/plans/PLAN-20260809-001-WP0R-RED-contract.md` (§8–§11 binding)
- Base SHA: `ad3b56e2e7bdc5a16381125d421de158dda6d94e` (`main@ad3b56e`, "docs(checkpoint): record PLAN-002 execution truth gates")
- Worktree: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r`, branch `codex/plan-20260809-001-wp0r`
- Executor: WP0R RED sub-agent (Claude), 2026-09-06
- Scope: this file is the executor's evidence only; the main-side independent review lands separately as `CHK-P001-WP0R-RED-independent.md` / `CHK-P001-WP0R-RED-gate.json`.

## 1. Deliverables added (tests only, `src/` untouched)

| Path | Lines | Purpose |
|---|---|---|
| `tests/orchestration/test_plan001_wp0r_red.py` | 822 | RED module: 23 `xfail(strict=True)` cases + 9 green controls/sentinels |
| `tests/orchestration/plan001_wp0r_support.py` | 563 | Assembly: scripted provider (records model effects + peer messages), recording subclass of the production `HydraMindExecutionHarness` (records child episodes, can kill a worker), Control admission spy, hub team recipes |

Every case drives `OrchestratorAgent.run_session` over a one-node workflow whose node is `execution_mode=team` with a hub `TeamSpec` declared `[coordinator, worker_a, worker_b]` (`coordinator_id="coordinator"`, members declare `role == id` so the provider's `role` IS the actor id). The path exercised is `run_session → RecordingHarness(HydraMindExecutionHarness).run_episode → AgentNodeInvoker._dispatch_team → CollaborationExecutor.invoke_team → NativeTeamExecutor.invoke → NativeTeamMemberRunner.run → AgentExecutionRuntime.invoke_child_episode → ControlPlane.admit_child_execution → child run_episode (delegation) → provider → consume_child_execution_outcome (GateResult) → commit_interaction_result`. No test calls a scheduler strategy.

Two hub recipes are used: `team/coordinator` (TEAM/COORDINATOR, `coordinator_summary`) and `delegation/coordinator` (DELEGATION/COORDINATOR, `collect`). DELEGATION is the only recipe on the base where the coordinator speaks BEFORE any worker, so it is the only one on which "the coordinator said X, then …" can even be constructed; TEAM/COORDINATOR is used where the contract names it (R-01, R-02, R-06 control, R-10).

## 2. Interpreter / path proof

```
cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r
PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1 /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -c "import hydramind; print(hydramind.__file__)"
→ /mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r/src/hydramind/__init__.py
```

The main venv's interpreter resolves `hydramind` to the WORKTREE `src` with that `PYTHONPATH`; nothing was installed.

## 3. Commands and exit codes

All commands run from the worktree root with `PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1` and the interpreter above (`PY` below).

| # | Command | Result | Exit |
|---|---|---|---|
| 1 | `PY -m pytest tests/orchestration/test_plan001_wp0r_red.py -q -p no:cacheprovider` | `9 passed, 23 xfailed` | 0 |
| 2 | `PY -m pytest tests/orchestration/test_plan001_wp0r_red.py -q -p no:cacheprovider --runxfail` | `23 failed, 9 passed` (exactly the 23 RED cases fail; all controls/sentinels pass) | 1 (expected) |
| 3 | `/mnt/d/code/agent/framework/HydraMind/.venv/bin/ruff check tests/orchestration/test_plan001_wp0r_red.py tests/orchestration/plan001_wp0r_support.py` | `All checks passed!` | 0 |
| 4 | `PY -m pytest tests/orchestration/test_collaboration.py tests/orchestration/test_interaction_resume.py tests/orchestration/test_s4_owner_boundary_red.py tests/control/test_durable_interaction.py tests/mas tests/kernel -q -p no:cacheprovider` | `111 passed` | 0 |
| 5 | `PY -m pytest tests/contract/test_plan002_outcome_truth.py tests/contract/test_protocol_outcomes.py tests/orchestration/test_native_team_e2e.py tests/orchestration/test_collaboration_runtime.py tests/orchestration/test_planner_prompt_envelope.py tests/orchestration/test_native_mas_planning.py tests/orchestration/test_dead_surface_freeze.py tests/control/test_interaction_turn_lease.py -q -p no:cacheprovider` (extra audit §8 groups A–H) | `154 passed` | 0 |
| 6 | `git diff --stat -- src` | (empty) | 0 |
| 7 | `git status --porcelain` | `?? tests/orchestration/plan001_wp0r_support.py` / `?? tests/orchestration/test_plan001_wp0r_red.py` | 0 |

No existing test file was modified. No commit, stage or push.

## 4. Per R-ID results

Legend for "observed": `xfailed` = plain pytest (strict xfail honoured); `FAILED*` = under `--runxfail` the desired assertion fails on the base; `PASSED` = green on base.

| ID | Test (parametrisation) | Expected on base | Observed (plain / `--runxfail`) | Causal finding on `main@ad3b56e` (production site hit) |
|---|---|---|---|---|
| R-01 | `test_r01_first_child_effect_is_the_coordinator` | RED | xfailed / FAILED* | Coordinator id `coordinator` is declared FIRST in `TeamSpec.members`, yet the first child model effect is `worker_a`. `CoordinatorStrategy.next_turn` (`kernel/scheduler.py:100-106`) via `collaboration_team.py:114`. |
| R-02 | `test_r02_assignment_target_selects_the_only_worker[{worker_a,worker_b}-{team/coordinator,delegation/coordinator}]` (4) | RED ×4 | xfailed ×4 / FAILED* ×4 | Coordinator said `assignment(worker_a)` → worker effects `(worker_a, worker_b)`; said `assignment(worker_b)` → worker effects `(worker_a, worker_b)`. Identical trajectory for both targets on both recipes. Under DELEGATION the assignment is produced BEFORE the workers and is still ignored. Strategy bound once at `collaboration_runtime.py:47`; `scheduler.py:97-113` / `172-205`. |
| R-03 | `test_r03_missing_or_invalid_decision_yields_zero_worker_effects[{empty,malformed,unknown_member}]` (3) | RED ×3 | xfailed ×3 / FAILED* ×3 | Coordinator output `""`, prose, or `assignment(worker_z)` (non-member): both workers still run; durable ends COMPLETED with 3 turns / 3 messages (expected: 1 turn, 0 worker effects). Admission reads no prior content (`session_durable_interactions.py:329-477`). |
| R-04 | `test_r04_subset_selection_returns_to_coordinator` | RED | xfailed / FAILED* | Coordinator selected only `worker_a` (2nd scripted episode = conclude, never requested). Effect trajectory `coordinator → worker_a → worker_b`; coordinator episodes = 1; `worker_a`'s output was seen by `worker_b`, not by the coordinator. Loop `collaboration_team.py:114-210`; visibility `collaboration_runtime.py:142-169`. |
| R-05 | `test_r05_first_round_conclude_completes_without_worker_effects` | RED | xfailed / FAILED* | Phase 1: coordinator's first output is `conclude` → workers still act (`worker_a, worker_b`). Phase 2: with only the coordinator committed (worker_a killed before any effect), the same `ControlPlane.commit_interaction_result` the executor calls (`collaboration_team.py:244-259`) rejects with `durable interaction cannot complete before every declared member turn` (`session_durable_interactions.py:666-675`); durable stays RUNNING, unchanged (version 6 → 6). |
| R-06 | `test_r06_delegate_does_not_read_peer_worker_output` | RED | xfailed / FAILED* | Under DELEGATION `worker_b`'s seed senders are `(coordinator, worker_a)`; it read `done-worker_a` with no coordinator relay. `DelegationStrategy.visible_messages` (`scheduler.py:200-205`). |
| R-06 control | `test_r06_control_hub_workers_see_no_peer_output` | GREEN | PASSED / PASSED | TEAM/COORDINATOR workers see `()`; the hub sees `(worker_a, worker_b)`. |
| R-07(a) | `test_r07_resume_after_assignment_commit_executes_only_the_assigned_worker` | RED | xfailed / FAILED* | Attempt 1: coordinator committed `assignment(worker_b)`, `worker_a` killed inside its admitted episode (turn 1 PENDING). After lease/node recovery, attempt 2 executed `worker_a` then `worker_b` (first resumed effect `worker_a`, not the assigned `worker_b`). `seed_from_durable` + same strategy (`collaboration_runtime.py:67-128`, `collaboration_team.py:87-100`). |
| R-07(b) | `test_r07_resume_after_worker_commit_returns_to_coordinator` | RED | xfailed / FAILED* | Attempt 1: `assignment(worker_a)`, `worker_a` committed, `worker_b` killed. Attempt 2's first effect is `worker_b`; the coordinator never gets the result back. `DurableMessage.in_reply_to` is never written (`session_durable_interactions.py:558-566`). |
| R-07 control | `test_control_resume_reuses_committed_coordinator_turn_without_replay` | GREEN | PASSED / PASSED | Committed coordinator turn is not re-run on resume; one coordinator message; `recovered_from_turn_index == 1`. |
| R-08 | `test_r08_invalid_durable_coordination_fact_fails_closed_before_worker_effect[{unknown_member,cross_interaction,producer_outcome_mismatch}]` (3) | RED ×3 | xfailed ×3 / FAILED* ×3 | Parent killed after the coordinator's commit and BEFORE any worker admission (no worker turn exists). On the fresh attempt the durable coordination fact is (a) naming non-member `worker_z`, (b) carrying a foreign `interaction_id`, (c) content diverging from the producer's admitted outcome. In all three, `worker_a` and `worker_b` produce model effects. (a) completes; (b)/(c) are rejected only at the FINAL commit (`committed child message is incomplete`), after both worker effects, and leave the durable interaction RUNNING. Worker admission binds only actor/attempt/parent/harness/trace/request digest (`session_durable_interactions.py:161-185`). |
| R-09 | `test_r09_debate_broadcast_is_omitted_from_capability_surface` | RED | xfailed / FAILED* | `require_executed_team` → no error; `validate_workflow_blueprint` → no error; `SessionService.create_session` admits; `PLANNER_SYSTEM` contains `debate/broadcast`; response shape advertises mode `debate`. `mas/capability.py:64`, `workflow_contract.py:116`, `builtin_prompts/planner.py:66`. |
| R-09 | `test_r09_debate_team_run_produces_zero_child_effects` | RED | xfailed / FAILED* | DEBATE/BROADCAST `[pro, con]` via `run_session` produced child effects `(pro, con, pro, con)`, durable COMPLETED with 4 turns. `DebateStrategy` (`scheduler.py:123-152`). |
| R-09 control | `test_r09_control_static_team_recipes_stay_executable[{broadcast,pipeline}]` (2) | GREEN ×2 | PASSED / PASSED | TEAM/BROADCAST and TEAM/PIPELINE `[m1,m2,m3]` complete; 3 turns / 3 messages; session COMPLETED. |
| R-10 | `test_r10_every_child_effect_is_admitted_gated_and_committed[{team/coordinator,delegation/coordinator}]` (2) | GREEN ×2 | PASSED / PASSED | For each of the 3 child model effects: the last Control admission before it names the same actor, returned a PENDING+leased turn, the child episode ran through the same (recursive) harness for that turn index, and the durable claim was still PENDING+leased at the moment of the model call. Final durable: 3 COMPLETED turns each with `committed_gate_result` + `admitted_outcome` (digest matches), leases cleared, one message per turn, typed coordinator outcome present for `coordinator_summary`. `agent_execution.py:183-258`. |
| R-11(a) | `test_r11a_planner_payload_without_semantics_does_not_project[{role,execution_mode,protocol}]` (3) | RED ×3 | xfailed ×3 / FAILED* ×3 | Through `ModelGoalPlanner.initial_plan` (MockProvider): missing `role` → projects `executor`; missing `execution_mode` → `direct`; team without `protocol` → `team/broadcast/collect/coordinator-arbitration`. `planning_payloads.py:161-163`, `:214-224`; `mas/contracts.py:87-93`. |
| R-11(b) | `test_r11b_vote_without_declared_options_reports_no_winner_on_wire` | RED | xfailed / FAILED* | VOTE `[v1,v2,v3]`, no `vote_options`, ballots `ship it` / `Ship it!` / `hold`: the orchestration wire payload (`team_invocation_result` → `vote_aggregation`) reports `winner="ship it"`, `tally={"ship it":2,"hold":1}`, all ballots `valid=True`. Control then rejects the commit (`vote aggregation requires admitted explicit options`) → node FAIL, durable RUNNING. `protocol_outcomes.py:209`; `collaboration_interaction.py:247-271`. |
| R-11(c) | `test_r11c_tie_rejection_marks_durable_interaction_failed` | RED | xfailed / FAILED* | VOTE `[v1,v2]` options `(approve,reject)`, ballots `approve`/`reject`: Control rejects (`tied vote aggregation has no admitted arbitration decision`), node decision FAIL, session FAILED, but durable interaction status is RUNNING (expected FAILED). `collaboration_team.py:244-259` outside the `try/except`. |
| R-11 control | `test_r11_control_declared_majority_completes_with_typed_outcome` | GREEN | PASSED / PASSED | Declared options with a 2:1 majority commit a typed `VoteOutcome` (`winner=approve`). |
| Base control | `test_control_base_trajectory_follows_declared_member_order[{team/coordinator,delegation/coordinator}]` (2) | GREEN ×2 | PASSED / PASSED | Positive control for R-01..R-05: TEAM/COORDINATOR → `(worker_a, worker_b, coordinator)`; DELEGATION → `(coordinator, worker_a, worker_b)`; durable turn order identical; session COMPLETED. |

Totals: 23 RED (xfail strict) + 9 GREEN = 32 collected.

Owner-matrix line per RED (contract §6): R-01/R-02/R-04 — Orchestration/Kernel (strategy) usurp the Coordinator's next-worker/target; R-03/R-11(a) — typed projection/defaults invent semantics; R-05 — Control derives business completion from `member_ids`; R-06 — Kernel visibility hands a Worker a peer result; R-07/R-08 — Orchestration re-plans on resume because Control holds no assignment/return fact; R-09 — capability surface advertises what cannot complete; R-11(b)/(c) — orchestration wire payload / failure path misreport vote truth.

## 5. Effect traces (recorded by the assembly; event = `kind:actor@turn_index`)

`admit` = `ControlPlane.admit_child_execution` returned (turn PENDING + leased); `child_episode` = child `run_episode` entered (delegation present); `model` = provider `complete` called; `crash` = scripted kill.

### R-02 (same TeamSpec `[coordinator, worker_a, worker_b]`)

| recipe | coordinator said | trajectory |
|---|---|---|
| team/coordinator | `assignment(worker_a)` | `parent_episode:coordinator, admit:worker_a@0, child_episode:worker_a@0, model:worker_a, admit:worker_b@1, child_episode:worker_b@1, model:worker_b, admit:coordinator@2, child_episode:coordinator@2, model:coordinator` |
| team/coordinator | `assignment(worker_b)` | identical to the row above |
| delegation/coordinator | `assignment(worker_a)` | `parent_episode:coordinator, admit:coordinator@0, child_episode:coordinator@0, model:coordinator, admit:worker_a@1, child_episode:worker_a@1, model:worker_a, admit:worker_b@2, child_episode:worker_b@2, model:worker_b` |
| delegation/coordinator | `assignment(worker_b)` | identical to the row above |

Durable after each run: COMPLETED, 3 turns, 3 messages, version 11; the coordinator's message content is its assignment JSON (re-serialised compactly, see §7).

### R-04 (DELEGATION, coordinator scripted `[assignment(worker_a), conclude]`)

```
parent_episode:coordinator, admit:coordinator@0, child_episode:coordinator@0, model:coordinator,
admit:worker_a@1, child_episode:worker_a@1, model:worker_a,
admit:worker_b@2, child_episode:worker_b@2, model:worker_b
```
model actors `(coordinator, worker_a, worker_b)`; coordinator episodes 1 (the scripted conclude was never asked for); peer senders seen: coordinator `()`, worker_a `(coordinator)`, worker_b `(coordinator, worker_a)`.

### R-05

Phase 1 (DELEGATION, coordinator scripted `[conclude]`): same trajectory shape as R-04; worker effects `(worker_a, worker_b)`; durable COMPLETED 3/3.

Phase 2 (fresh session, `worker_a` killed inside its admitted episode):
```
parent_episode:coordinator, admit:coordinator@0, child_episode:coordinator@0, model:coordinator, admit:worker_a@1, crash:worker_a@1
```
durable before `commit_interaction_result`: RUNNING, version 6, turns `[(0,coordinator,completed),(1,worker_a,pending)]`, 1 message (the conclude). Control error: `durable interaction cannot complete before every declared member turn`. Durable after: identical (version 6, RUNNING).

### R-07(a) (DELEGATION, `assignment(worker_b)`, worker_a killed in its episode)

```
attempt 1: parent_episode:coordinator, admit:coordinator@0, child_episode:coordinator@0, model:coordinator, admit:worker_a@1, crash:worker_a@1
durable at crash:      RUNNING v6, turns [(0,coordinator,completed),(1,worker_a,pending)], messages [(0,coordinator,assignment(worker_b))], recovered_from_turn_index=None
durable after recover: RUNNING v7, same turns, recovered_from_turn_index=1
attempt 2: parent_episode:coordinator, admit:worker_a@1, child_episode:worker_a@1, model:worker_a, admit:worker_b@2, child_episode:worker_b@2, model:worker_b
durable after resume:  COMPLETED v14, turns [(0,coordinator),(1,worker_a),(2,worker_b)] all completed, 3 messages, recovered_from_turn_index=1
```
Resumed model actors `(worker_a, worker_b)`; the coordinator was not re-asked (control test green) but its decision was not honoured either.

### R-07(b) (DELEGATION, `assignment(worker_a)`, worker_b killed in its episode)

```
attempt 1: parent_episode:coordinator, admit:coordinator@0, child_episode:coordinator@0, model:coordinator, admit:worker_a@1, child_episode:worker_a@1, model:worker_a, admit:worker_b@2, crash:worker_b@2
durable at crash: RUNNING v9, turns [(0,coordinator,completed),(1,worker_a,completed),(2,worker_b,pending)], messages [coordinator assignment(worker_a), worker_a done-worker_a]
attempt 2: parent_episode:coordinator, admit:worker_b@2, child_episode:worker_b@2, model:worker_b
durable after resume: COMPLETED v14, recovered_from_turn_index=2, 3 turns / 3 messages
```
Resumed model actors `(worker_b)`; the coordinator never receives `worker_a`'s result.

### R-08 (DELEGATION, parent killed before worker_a's admission)

| fault | durable fact presented at resume | attempt 2 trajectory | resumed worker effects | resume outcome | durable after |
|---|---|---|---|---|---|
| unknown_member | RUNNING v4, 1 turn, message `assignment(worker_z)` | `admit:worker_a@1, child_episode:worker_a@1, model:worker_a, admit:worker_b@2, child_episode:worker_b@2, model:worker_b` | `(worker_a, worker_b)` | `complete` | COMPLETED v12 |
| cross_interaction (coordinator message `interaction_id="interaction-foreign-session"`) | RUNNING v4 | same | `(worker_a, worker_b)` | `fail`: `child execution admission conflict: committed child message is incomplete` | RUNNING v11 (3 completed turns, never FAILED) |
| producer_outcome_mismatch (coordinator message content ≠ admitted outcome) | RUNNING v4 | same | `(worker_a, worker_b)` | `fail`: same message | RUNNING v11 |

Aside (not a RED case, recorded for the judgment): if the crash happens INSIDE worker_a's admitted episode instead (a PENDING worker turn with a recorded `request_digest` exists) and the coordinator's message content is then tampered, attempt 2 is rejected at worker_a's admission with `request_digest is …, not …` and produces zero worker effects. That protection is incidental: it is the recovered turn's request identity (which happens to embed the seed messages under DELEGATION), not a binding of the coordination fact to its producer; it does not exist when no worker turn was admitted (rows above), and under TEAM/COORDINATOR workers carry no coordinator content in their request at all.

## 6. Durable before/after counts

| Case | Before | After | Note |
|---|---|---|---|
| R-02/R-03/R-04/R-05 phase 1 (fresh run) | no interaction | COMPLETED, 3 turns, 3 messages, version 11 | R-03 expected 1 turn / 1 message / 0 worker effects |
| R-05 phase 2 | RUNNING, 2 turns (1 completed + 1 pending), 1 message, v6 | unchanged, v6 | Control rejected completion; zero write |
| R-07(a) | RUNNING v6 (1 completed, 1 pending) → v7 after recovery | COMPLETED v14, 3 turns, 3 messages | resumed worker = declared-next, not assigned |
| R-07(b) | RUNNING v9 (2 completed, 1 pending) | COMPLETED v14 | resumed actor = declared-next, not coordinator |
| R-08 unknown_member | RUNNING v4 (1 completed) | COMPLETED v12 | invalid target accepted end-to-end |
| R-08 cross_interaction / producer_outcome_mismatch | RUNNING v4 | RUNNING v11, 3 completed turns | rejected post-effect, never FAILED |
| R-09 DEBATE | none | COMPLETED, 4 turns, 4 messages | pro/con effects ×2 rounds |
| R-11(b) | none | RUNNING v10, 3 completed turns, outcome None | node FAIL, wire winner `ship it` |
| R-11(c) | none | RUNNING v7, 2 completed turns, outcome None; session FAILED | expected interaction FAILED |

## 7. Deviations from the contract and why

1. **R-07/R-08 constructed on DELEGATION/COORDINATOR, not TEAM/COORDINATOR.** On the base only DELEGATION produces a coordinator output BEFORE a worker acts, so "crash after the assignment commit" is only constructible there. R-01/R-02/R-10 cover TEAM/COORDINATOR; R-02 is parametrised over both recipes. The resume path under test (`collaboration_team.py:87-100`, `collaboration_runtime.py:67-128`) is protocol-independent.
2. **R-08 "stale" not a separate case.** A consumed assignment presented again is what R-07(b) already observes (assignment(worker_a) consumed, resume runs worker_b); "digest mismatch" is the `producer_outcome_mismatch` row. The `producer_outcome_mismatch` crash point was moved to "before the worker's admission" after observing the incidental request-digest rejection described in §5 (which would have made the case green on base for the wrong reason).
3. **R-05 has two halves.** The "Control accepts completion after conclude" half cannot be reached through the loop on the base (workers are always scheduled), so the Control rule is exercised by calling `ControlPlane.commit_interaction_result` directly — the exact call the executor makes at `collaboration_team.py:244-259` — over a real, gated, partially-acted interaction. The trajectory half remains the primary production-path assertion.
4. **R-11(b) observation seam.** The wire payload is computed and then discarded when Control rejects the commit (no event carries it in full: `content_preview` is 160 chars). The test wraps `collaboration_team.team_invocation_result` at module level (a spy that calls the real function) to capture the production payload; nothing in `src/` changed.
5. **R-09 admission assertion** uses `require_executed_team`, `validate_workflow_blueprint` and `SessionService.create_session`, plus the planner prompt constants; the zero-effect half runs the DEBATE team through `run_session`.
6. **Child report re-serialisation (finding, not deviation).** `default_report_builder` (`agent_invocation.py:81-88`) parses JSON-shaped child content into `report.output`, so `final_result` is `None` and the durable message content is a compact re-serialisation (`{"assignment":{"target":…}}`) of what the coordinator said; the literal text is lost. R-10 compares parsed JSON for that reason. This is the only place on the base where a coordinator decision is already "parsed", and it is a report shaping rule, not a coordination projection.
7. **R-08 (b)/(c) and R-11(b)/(c) share the failure-path gap**: every Control rejection at final commit leaves the durable interaction RUNNING because `commit_interaction_result` sits outside the executor's `try/except`.

## 8. Scope proof

```
$ git diff --stat -- src
(empty)
$ git diff -- src | wc -l
0
$ git status --porcelain
?? tests/orchestration/plan001_wp0r_support.py
?? tests/orchestration/test_plan001_wp0r_red.py
```

Ruff: `All checks passed!` on both new modules. Focused regressions (command 4): `111 passed`; extra audit-group suites (command 5): `154 passed`. No existing test modified; no `src/` hook, flag or seam.
