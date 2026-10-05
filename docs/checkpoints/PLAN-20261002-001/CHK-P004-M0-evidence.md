# CHK-P004-M0 Evidence — PLAN-20261002-001 M0

- Worktree: `HydraMind-plan-20261002-001-m0`, branch `codex/plan-20261002-001-m0`, HEAD `ab24fa2` (uncommitted diff).
- Contract: `dev-notes/plans/PLAN-20261002-001-M0-contract.md` (main worktree, read-only).
- Executor: p004-m0-executor, 2026-10-04.

## Done signals

### 1. Typed replan feedback from Control durable facts
- Before: `revise_plan(goal, plan, feedback: tuple[str, ...])` only; `feedback_for_replan` strings (gate evaluator feedback + failed verifier refs). No team conclusion, no turn verdicts.
- After:
  - `orchestration/goal_repair.py:37-80` `ReplanTurnVerdict`, `ReplanNodeFacts`; `:83` `node_facts_for_replan(session, gate)`; `:146-180` attempt lookup / output text / bounding helpers.
  - `orchestration/goal_repair_runtime.py:36` `PlanRevisionFn` Protocol (`node_facts` kw-only); `:81` external REPLAN and `:111` auto-repair pass `node_facts_for_replan(session, gate)`. Trigger conditions unchanged.
  - `orchestration/planning_contracts.py:365-367` `PlannerProvider.revise_plan(..., *, node_facts=None)` (outside original whitelist; **approved by team-lead as a whitelist amendment**, 3 lines).
  - `orchestration/goal_agent.py` `revise_goal_session(..., *, node_facts=None)` forwards to the planner.
  - `orchestration/planning.py` `ModelGoalPlanner.revise_plan(..., *, node_facts=None)`; `builtin_prompts/planner.py:152-162` renders `node_facts` into the `revise_plan` request payload when present.
- Durable-fact read path: `GoalRepairRuntime` → `control.service.get_session(session_id)` (existing getter) → `gate.result` (verdict, `consumed_verifier_evidence`) + `session.nodes[gate.node_key].attempts[id == gate.result.subject.execution_id]` (fallback: last attempt) `.admitted_outcome.report.output` (fallback: `attempt.output`) with the `collaboration` wire key **excluded** + `session.durable_interactions[durable_interaction_id(session.id, node_key)]` → `.outcome.coordinator.summary` and `.turns[*].committed_gate_result.verdict`. No events, memory or wire payload read. No new durable fields; no session_service change.
- Test: `tests/orchestration/test_goal_repair_runtime.py:388` — tampering the stored `collaboration` payload (attempt.output and admitted report.output) after commit yields equal `ReplanNodeFacts` and byte-identical rendered `revise_plan` prompt; wire/transcript text never appears.

### 2. Bounded
Schema `ReplanNodeFacts`: `node_key, gate_id, gate_name, gate_verdict, failed_verifiers[], output_summary, output_truncated, coordinator_summary?, coordinator_summary_truncated, turn_verdicts[], turn_verdicts_omitted`. `ReplanTurnVerdict`: `turn_index, agent_id, status, gate_verdict?` (no message content).
Caps (`goal_repair.py:26-29`): `NODE_OUTPUT_SUMMARY_MAX_CHARS=1200`, `COORDINATOR_SUMMARY_MAX_CHARS=2000`, `MAX_TURN_VERDICTS=16` (latest kept, older counted in `turn_verdicts_omitted`); truncated text ends with `...[truncated]` and sets the flag. Test: `test_goal_repair_runtime.py:447`.

### 3. Identity = orchestrator (routing unchanged)
- `planning.py:37` `ORCHESTRATOR_ROLE="orchestrator"` is the identity: invocation record `actor`, event `actor` and `detail.role`, memory purposes `planner.*` → `orchestrator.*` (`:101`, `:165`).
- `planning.py:41` `PLANNING_ROUTE_ROLE="planner"`; `:67` the provider route role default stays `"planner"` (unchanged value), so `ModelRouter` still resolves `RouteRole.PLANNER` (`HYDRAMIND_PLANNER_*`, default kimi). The record/event expose it as `route_role`. **Routing unification deferred to owner decision** (team-lead ruling, 2026-10-04).
- Prompt: `PLANNER_SYSTEM` now opens "You are the HydraMind session orchestrator. Plan or revise goal execution." (rest unchanged; constant name kept — rename would touch 4 test files); repair instruction says "orchestrator response". Request key `planner_json_repair` and task-role vocabulary unchanged.
- `goal_repair_runtime.py:138` actor stays `"orchestrator"`.
- Not changed: `planner_diagnostics` dict (`"planner": <class name>`; `planning_diagnostics.py` not whitelisted).
- Test pinning the route: `test_model_goal_planner.py:528` (`invocations[0].role == "planner"`, `ModelRouter.from_env({}).resolve(...)` is `RouteRole.PLANNER`, record actor `orchestrator`).

### 4. Observability for cost
- New kind `ObservationEventKind.ORCHESTRATOR_PLANNING_COMPLETED = "orchestrator_planning_completed"` (`observability/events.py:48`). Not reusing `MODEL_INVOKE_COMPLETED`: that kind feeds `memory/episode_projector`, `cli_doctor` counts and per-node trace stats; adding session-scope calls there would change memory/doctor behavior.
- Emitted by `GoalDrivenOrchestratorAgent._emit_planning_completed` (`goal_agent.py:257`): once after session creation for `initial_plan` (no session id exists earlier), once per `revise_goal_session`. Fields: `session_id`, `node_key` (revise with facts), `actor="orchestrator"`, `source="orchestration"`, `detail{role="orchestrator", operation, actor, route_role="planner", invoke_attempts, model_id, usage{input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens}}` (usage summed across retries/repairs, `planning_invocation.py:134`).
- Carrier: `plan/delta.metadata["orchestrator_invocation"]` (transient); stripped from the initial plan before admission (`goal_agent.py:124-128`), never copied by `apply_delta` — not persisted.
- Gap: failed plan/revise operations (exception) emit no event.
- Test: `test_model_goal_planner.py:477` counts 2 events (initial + revise), usage 11/7 and 5/3, `route_role`, persisted annotations without the key.

### 5. Docs
`docs/architecture/40-orchestration.md` §7.2 (12 lines): one orchestrator (actor; planner model route retained), two scope entry points, `ReplanNodeFacts`, ADR-0014 draft as direction.

### 6. Guards
| Check | Result |
|---|---|
| `pytest -q -p no:cacheprovider` (full) | 1489 passed / 0 failed (baseline 1485; +4 new) |
| `ruff check src tests --no-cache` | All checks passed |
| `mypy --strict src` | no issues, 150 files |
| `git diff --check` | clean |
| Net src delta | +334 / −39 (net +295) |

## Test ledger
| File | Change | Reason |
|---|---|---|
| `tests/orchestration/test_goal_driven_runtime.py` (5 fake planners) | accept `node_facts` kw | input-shape migration |
| `tests/orchestration/test_goal_repair_runtime.py` (5 fakes, helper `output=`) | accept `node_facts` kw; optional report output | input-shape migration |
| new: `test_replan_facts_come_from_durable_team_outcome_not_wire_payload`, `test_replan_facts_are_bounded_and_mark_truncation`, `test_orchestrator_plan_and_revise_each_emit_one_countable_event`, `test_orchestrator_identity_keeps_the_planner_model_route` | — | signals 1, 2, 3, 4 |

No existing test assertion on provider role changed (routing kept); earlier role-pin migrations in proof_truth / worker_host / cli_runtime / model_goal_planner were reverted after the routing ruling.

## Negative cases
Trigger conditions, decision kinds, `mas/`, `DurableInteraction`, node attempt model, `harness/`, `gating/`, `control/execution_profile.py`, team loop: untouched. No scoring of feedback content (pure assembly + truncation). Out-of-whitelist touch: `planning_contracts.py` protocol signature only (approved amendment). Model routing unchanged.

## Commands
`PYTHONPATH=$PWD/src PYTHONDONTWRITEBYTECODE=1 /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest -q -p no:cacheprovider`; `... -m ruff check src tests --no-cache`; `... -m mypy --strict src`; `git diff --check`.
