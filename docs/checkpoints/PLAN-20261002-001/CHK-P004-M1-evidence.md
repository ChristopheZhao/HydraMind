# CHK-P004-M1 Evidence — PLAN-20261002-001 M1

- Worktree `HydraMind-plan-20261002-001-m0`, branch `codex/plan-20261002-001-m0`, HEAD `45a270d` (M0) + uncommitted M1 diff. Not staged / committed / pushed.
- Contract: `dev-notes/plans/PLAN-20261002-001-M1-contract.md` (main worktree, read-only); ADR-0014 in `docs/architecture/90-decisions.md`.
- Executor: M1 finishing agent (third executor; first two lost to restarts), 2026-10-07. Progress log: `CHK-P004-M1-progress.md`.

## In 1–8: file / line, before → after

| In | Before (45a270d) | After |
|---|---|---|
| 1 Decision fact | plan/revise left no session fact; `GoalWorkflowRevision` → `apply_goal_workflow_revision` | `control/models.py:504` `OrchestratorDecisionFact`; `RuntimeSession.orchestrator_decisions` `:556`; written by `session_decisions.py:111` `record_initial_plan` (in the create put, `session_service.py:275`) and `:278` `record_fact` (in the decision put, `session_service.py:1372` `commit_orchestrator_decision`) |
| 2 Typed resolution | `goal_repair_runtime.repair_decision_for_delta` synthesized REPLAN and requeued | `PlanDelta.resolution` (`planning_contracts.py:355`, payload `planning_payloads.py:121`); Control maps it `session_decisions.py:46` and validates `:220` / `:257`; applied in the same put as fact + revision. `repair_decision_for_delta`, `GoalRepairRuntime`, `apply_goal_workflow_revision`, `GoalSessionState.apply_plan_delta`, `GoalDrivenOrchestratorAgent.apply_plan_delta/revise_goal_session` deleted |
| 3 Triggers | revise only after a failed-verifier gate (any profile); goal run completed mechanically | `goal_repair_runtime.py:52` `decision_trigger`; loop `:88` `run`; (a) `agent.py:302`/`:422` returns `READY_SET_EMPTY` (`control_decisions.py:26`); (b) `session_decisions.py:74` `delivery_check_failed`; (c) `agent.py:398`/`:576` |
| 4 Completion | autonomous == mechanical completion on empty ready set | `PlanDelta.complete` (`planning_contracts.py:354`) → `SessionTransitionProposal` via `agent.py:503` → gated in `control_plane.py:496`, applied `session_service.py:1822`; non-decision completion of an autonomous session refused `session_service.py:1811`; empty delta = `NO_CHANGE` |
| 5 Budget | `max_auto_repairs` (default 1 in `runtime_bundle`), `auto_repair_attempts_used` | `EffectiveExecutionProfile.max_decision_rounds` / `decision_rounds_threshold` (`models.py:114`, validator `:118`), `identity_version="2"` `:107`; `RuntimeSession.decision_rounds_used` `:547`, `decision_rounds_remaining` `:593`; reserve before invoke `session_decisions.py:133` / `session_service.py:1349`; no default anywhere (`runtime_bundle.py` passes through) |
| 6 Mode field | none | `SessionOrchestration` `states.py:77`; required `RuntimeSession.orchestration` `models.py:530`; admitted `session_decisions.py:88` from `create_session` (`session_service.py:210`, expects DECLARED) / `create_goal_session` (`:235`, expects AUTONOMOUS) |
| 7 Replan facts | `node_facts_for_replan(gate)` (one gate node) | `goal_repair.py:102` `returned_node_facts` (every node with a committed gate result since the last fact), durable reads only; prompt `builtin_prompts/planner.py` takes a tuple + `decision` |
| 8 Events | completed only, no trigger/round; failures silent | `ORCHESTRATOR_PLANNING_FAILED` `events.py:49`; `goal_repair_runtime.py:247` `emit` adds `trigger`, `round`, `error`/`error_type`; initial-plan failure `goal_agent.py:140` |

## Decision fact: structure and location
`OrchestratorDecisionFact{actor, kind∈{plan,revise,no_change,complete}, round≥1, trigger∈{initial,ready_set_empty,acceptance_failed,budget_near,human_replan}, delta_digest, base_workflow_digest, result_workflow_digest, node_key?, resolution?, gate_decision_id?, decided_at}` (frozen, extra=forbid). Lives in the existing `RuntimeSession` (list), no new aggregate. Input `OrchestratorDecision` (`models.py:640`). Actor: orchestrator for initial plan (`session_decisions.py:122`) and resolutions (`:251`, both orchestrator paths — verified); human REPLAN records the human (`:291`).

## Resolution mapping (Control applies, never synthesizes)
| resolution | gate action | admission | post-check |
|---|---|---|---|
| redo | REVISE (requeue) | — | node in blueprint and QUEUED |
| replace | REVISE | requires `revision` | node removed from blueprint (STALE) |
| accept | APPROVE | gate subject proposal must be COMPLETE | node COMPLETED, no requeue |
| fail_session | REJECT → session FAILED | no `revision` | — |
Missing resolution on `acceptance_failed`, resolution on any other trigger, gate not a delivery-check failure, stale base, wrong round → `OrchestratorDecisionRefusedError` before the put; round stays consumed. Human REPLAN on an autonomous session goes only through the decision path (`session_service.py:1190`).

## Trigger implementation
`GoalDecisionRuntime.run` loops `agent.run_session` → `decision_trigger`: `READY_SET_EMPTY`→(a); `AWAIT_GATE` with `delivery_check_failed`→(b); `CONTINUE` (only returned early when `remaining ≤ k`)→(c); anything else (incl. REQUIRES_DECISION without a failed delivery check) returns to the caller → AWAIT_GATE for a human. `decide` reserves, invokes, submits; only `OrchestratorDecisionRefusedError` / `InvalidTransitionError` = refused round → emit FAILED event → next round; exhaustion → FAILED. Any other exception propagates (see owner ruling 4). Delivery checks = positive allowlist `{artifact-exists, artifact-containment}` (`session_decisions.py:52`); neither the semantic nor the contract-provenance profile is referenced (provenance is Gate mechanics and only emits NOT_PROVEN — owner ruling 2026-10-07).

## Budget fields and identity v2 impact
Autonomous: both fields required, `threshold < max`; declared: both None (refused otherwise). Round 1 = initial plan. CLI: `--max-decision-rounds`, `--decision-rounds-threshold` (goal, worker goal-once/loop/daemon; worker values must match admitted). Persisted-session impact: (1) any pre-M1 profile carries `max_auto_repairs` → `extra=forbid` validation error; (2) any pre-M1 `RuntimeSession` (declared or goal) lacks the required `orchestration` → load fails. Both fail closed (`test_v1_profile_with_max_auto_repairs_fails_closed`, `test_persisted_session_without_mode_fails_closed`); no migration shim (AGENTS.md §5). Existing stores must be recreated.

## Deletions
`repair_decision_for_delta`, `GoalRepairRuntime` (+`maybe_auto_repair`, `prepare_gate_decision`), `gate_has_failed_verifiers`, `GoalWorkflowRevision`, `SessionService/ControlPlane.apply_goal_workflow_revision`, `reserve_auto_repair_attempt`, `auto_repair_attempts_used` (method + field), `GoalSessionState.apply_plan_delta`, `GoalDrivenOrchestratorAgent.apply_plan_delta/revise_goal_session/_emit_planning_completed`, `max_repair_attempts` ctor arg, `--max-auto-repairs`. `grep DecisionAction.REPLAN src`: only `session_decisions.py:202`, `session_service.py:1186/1315`, `goal_repair_runtime.py:121` — all the human path.

## This session's changes on top of the inherited diff
- `session_decisions.delivery_check_failed`: semantic-ref exclusion → positive deterministic allowlist (removes the coupling to `SEMANTIC_PROFILE_REF`).
- Decision loop moved from `goal_agent.py` into `GoalDecisionRuntime.run/resume` (restores `test_goal_agent_delegates_repair_runtime` without changing it).
- `orchestrator_decisions[-1]` → `next(reversed(...))` in `control_plane.py`/`goal_repair.py` (fact lookup, not team-protocol enablement; protocol-semantics invariant left unchanged).
- ADR-0012 status: amendment already at the end of the status paragraph (line 525); no edit needed. Removed trailing blank line at EOF (diff --check).

## Test ledger (semantic migrations; no assertion weakened)
| File | Change | Reason |
|---|---|---|
| ~35 files (control, gating, orchestration, runtime, observability, acceptance, scenarios) | add `orchestration=DECLARED` to declared creates | D4 explicit mode; mechanical |
| `tests/gating/*` (4) | same mechanical kwarg only | src under `gating/` untouched |
| `contract/public_api_snapshot.json` | −`GoalWorkflowRevision`, +8 M1 exports | intentional API change |
| `goal_control.py` | budget constants, CLI args, completion content, `verifier_gate_fn`, `human_review_gate_fn` | shared fixtures; budget has no src default |
| `orchestration/test_goal_repair_runtime.py` | rewritten (8 → 24 tests, 32 items); M0 tamper/bounded facts kept | repair runtime deleted; M1 negatives |
| `orchestration/test_goal_driven_runtime.py` | planners answer `decision`; delivery failure → typed resolution; human REPLAN via human-review gate; declines/zero-budget → refusal+exhaustion tests; delta add/remove via orchestrator decisions | D1/D5/D6/D7 |
| `control/test_session_service.py`, `contract/test_plan002_proof_truth.py`, `orchestration/test_goal_session_state.py`, `runtime/test_execution_sot_wp0_red.py` (r05) | goal revision through `commit/consume_orchestrator_decision` (reserved round, zero-write snapshot after reserve); refused unproducible revision asserted via FAILED event + unchanged blueprint; race asserts refusal + concurrent snapshot | typed decision path |
| `test_goal_session_state.py` | prior agent set DECLARED for goal sessions → AUTONOMOUS | correctness |
| CLI/runtime/worker/memory tests | explicit budget; scripted orchestrator `complete`; missing-artifact cases renamed and now FAILED via `fail_session` | D1, D5(b) |
| `test_queue_idempotency.py`, `test_negative_acceptance.py` | duplicate reserve on decision budget → cap holds, FAILED | D7 |
| `test_model_goal_planner.py` | events carry trigger/round | In 8 |

## Negative case → test
| Case | Test |
|---|---|
| 2-node chain, one orchestrator invocation | `test_goal_repair_runtime.py:146` (initial + exactly 1 revise, on ready_set_empty; no per-node call) |
| empty delta on empty ready set ≠ complete | `:179` |
| budget exhausted → FAILED (not AWAIT_GATE / complete) | `:403`, `test_goal_driven_runtime.py:879`, `:836` |
| accept does not requeue | `:256` |
| missing resolution: zero writes, round counted | `:336` (+ `test_goal_driven_runtime.py:836`, `:357` event) |
| REQUIRES_DECISION → human | `:210`, `:233`, `test_goal_driven_runtime.py:653` |
| tampered committed bytes don't affect admission | `:600` |
| declared: mechanical completion, 0 orchestrator calls | `:442`, `:424` |
| mode missing / mismatched: zero writes | `:497`, `:530`, `:552` |

## Guards
| Check | Result |
|---|---|
| full pytest | **1513 passed / 0 failed** (baseline 1489; +24; 1508 at `fceaca1`, +2 provenance, +3 refusal narrowing) |
| `ruff check src tests --no-cache` | All checks passed |
| `mypy --strict src` | no issues, 151 files |
| `git diff --check` | clean |
| `harness/`, `mas/`, `gating/` src | zero changes |
| src net vs `45a270d` | +1343 / −438 → **net +905** (incl. new `session_decisions.py`; vs `fceaca1`: +38 / −18) |

## Owner rulings (2026-10-07, M1 scope)
1. **NOT_PROVEN stays with a human.** It halts to AWAIT_GATE for a human decision as before; `BLOCK` already fails. No code change.
2. **Provenance removed from the delivery-check allowlist.** It is Gate mechanics (evidence ↔ declared TaskContract binding) and only emits `NOT_PROVEN`, so it is never trigger (b). `_DELIVERY_CHECK_PROFILE_REFS = {artifact-exists, artifact-containment}` (`session_decisions.py:52`). Test: `test_contract_provenance_is_gate_mechanics_not_a_delivery_trigger`.
3. **No backward compatibility.** Pre-M1 sessions fail closed; stores are cleared and rebuilt; no migration or shim.
4. **`_REFUSALS` narrowed (no swallowed errors).** The decision loop now loops only on `OrchestratorDecisionRefusedError` / `InvalidTransitionError` (`goal_repair_runtime.py:50`). Refusals are raised only at explicit boundaries: unparseable orchestrator output (`PlannerOutputError(ValueError)`, `planning_invocation.py`, raised by the planner's final parse/repair failures) wrapped in `decide`; candidate admission (`apply_delta` + proof-producer validation) in `GoalDecisionRuntime._decision`; Control revision admission (admission callable + blueprint validation) in `commit_orchestrator_decision`. Any other exception propagates with no refusal event and no further round; the round reserved before invocation stays counted (D7). Tests: `test_planning_defect_propagates_without_refusal_or_extra_round` (planner / fact assembly), `test_unparseable_orchestrator_output_is_a_refused_round`. Residual: inside `ModelGoalPlanner` a defect in payload parsing still surfaces as `PlannerOutputError` (pre-existing `except ValueError` repair path).

## Semantic verifier wiring into the node gate (for WP-R; untouched in M1)
- Construction: `runtime_verification.py:29-37` adds `SemanticArtifactVerifierRunner` to `CompositeVerifierRunner`; used at `runtime_bundle.py:165` (goal) and `:237` (workflow file).
- Runner: `orchestration/verification.py:253` (LLM judge, prompts `builtin_prompts/semantic_verifier.py`, parsing `verification_semantic.py`); emits `VerifierResult` with `SEMANTIC_PROFILE_REF` at `verification.py:311-314`, `:534-537`.
- Invocation inside the episode: `agent_invocation.py:231`, `explicit_submit_execution_harness.py:399` (`verifier_runner.verify`) → `ExecutionEpisodeOutcome.verifier_evidence`.
- Obligation → REQUIRED gate: `control/verifier_contracts.py:61-64` (profile map), `:101-103`, `:116-128` (required/implemented `artifact.semantic.*`).
- Gate consumption: `gating/evaluators/verifier_feedback.py:132-140` (semantic invocation provenance), `:151`, `:206-214` (rubric consistency) → REQUIRES_DECISION / NOT_PROVEN in the node gate.
- M1 coupling: none — trigger (b) allowlist does not name the semantic profile, so a semantic FAILED verdict routes to a human (AWAIT_GATE).
