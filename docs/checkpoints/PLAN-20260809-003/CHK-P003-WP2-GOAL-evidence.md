# CHK-P003-WP2-GOAL evidence — admitted goal profile and cache binding

- Plan: `PLAN-20260809-003`
- Slice: `WP2 — goal admitted runtime profile and authoritative cache binding`
- Git anchor: `967af661504cb583e0465adfa1d9e04db653eea3`
- Prerequisite: `CHK-P003-WP1-STATIC` gate `pass`
- Status: implementation evidence only; checkpoint verdict belongs to the main agent
- Authorized repair: R-03, R-04, and R-05 only

## Outcome

Queued goal admission now resolves the execution-affecting values once and commits
them with the admitted workflow in the existing `RuntimeSession` snapshot. Goal
workers authoritative-read that session before constructing a runtime: omitted
worker inputs consume the admitted values, while explicit mismatches produce a
typed retryable failure before bundle construction, attempt/lease acquisition,
model/tool/child effects, or durable mutation.

Goal-agent cache reuse now occurs only after an authoritative session read and is
bound to `(session_id, workflow_digest, effective_profile.canonical_identity)`.
Control workflow revision therefore causes an authoritative rebuild instead of
executing the stale cached role. Goal auto-repair also validates the same binding
before reserving durable repair budget or invoking the Agent planner.

The profile constrains already-selected execution configuration. It does not
select a plan, role, next task, continue/stop decision, completion, provider, or
business result.

## Production call edges

### Goal creation and atomic admission

```text
hydramind.runtime.create_queued_goal_session
  -> runtime_execution.create_queued_goal_session
  -> runtime_queue.create_queued_goal_session
  -> build_goal_runtime_bundle
       -> resolve empty PromptLibrary identity
       -> resolve memory booleans/kind/path
       -> resolve max_tool_rounds=4 and max_auto_repairs=1 when omitted
       -> EffectiveExecutionProfile(...)
       -> GoalDrivenOrchestratorAgent(..., profile)
  -> GoalDrivenOrchestratorAgent.start_goal (Agent planner owns plan content)
  -> GoalSessionState.create_session
  -> ControlPlane.create_goal_session
  -> SessionService.create_goal_session
  -> session_lifecycle.create_runtime_session
  -> SessionStore.put(workflow blueprint/digest + profile in one snapshot)
```

`metadata.runtime_overrides` is reserved and rejected at goal-session creation.
Production creation no longer writes it and production resume no longer reads,
merges, or falls back to it.

### Queued goal resume

```text
hydramind.runtime.run_queued_goal_session_once / loop
  -> runtime_queue builds QueuedGoalSessionOrchestrator (no semantic queue payload)
  -> QueueExecutionHost delivery
  -> QueuedGoalSessionOrchestrator.run_session
       -> SessionService.get_session (authoritative read)
       -> validate persisted blueprint hashes to workflow_digest
       -> require complete admitted goal profile and current empty-prompt identity
       -> require every explicit worker input to equal the admitted value
       -> build_goal_runtime_bundle using admitted values only
  -> GoalDrivenOrchestratorAgent.run_session
       -> authoritative SessionService.get_session before cache lookup
       -> recover and validate authoritative goal-plan projection
       -> exact-match admitted/current profile
       -> cache lookup by session id + workflow digest + derived profile identity
       -> rebuild GoalSessionAgent from authoritative plan on cache miss/revision
  -> OrchestratorAgent / ExecutionHarness / GateResult / atomic Control commit
```

`GoalExecutionBindingError` extends the existing typed execution-binding error.
`QueueExecutionHost` maps it to
`WorkerRunResult(status="error", delivery_action=NACK_RETRY)`. Queue metadata
continues to carry delivery context only.

### Revision and repair ordering

```text
Control.apply_goal_workflow_revision -> new authoritative workflow_digest
  -> next GoalDrivenOrchestratorAgent use reads the session first
  -> old cache tuple cannot match
  -> stale per-session entries are dropped
  -> agent is rebuilt from the revised role/plan

GoalRepairRuntime auto-repair
  -> authoritative agent/profile validation
  -> Control-owned durable repair-budget reservation
  -> Agent planner revise call
  -> revised digest forces the same authoritative rebuild before resume
```

## Durable sufficiency

WP2 adds zero `RuntimeSession` fields. It reuses the single WP1 field:

```text
effective_execution_profile: EffectiveExecutionProfile | None
```

For a goal session, creation resolves and persists exactly the RED-proven values:
empty/default goal prompt identity, episodic/agent memory booleans, memory-store
kind/path, tool rounds, and repair budget. Default goal creation durably records
`False/False/None/None/4/1`; enabled memory without an explicit backend resolves
to the existing `memory` backend. `canonical_identity` remains derived from the
profile value and is not another field or ledger.

Public creation evidence round-trips the complete profile through both
`RuntimeSession` JSON and `SqliteSessionStore`, with full session equality. No
profile digest field, metadata override, cache ledger, registry, manifest,
second store, migration path, or queue semantic payload was added. The WP0 REDs
therefore prove no further durable field gap.

## Requirement matrix

| Requirement | WP2 result | Production-path evidence |
|---|---|---|
| R-03 explicit goal-worker mismatch | PASS by typed pre-effect rejection | Public queued goal + real worker host returns `GoalExecutionBindingError`/`NACK_RETRY`; bundle is not built, provider invocation count is unchanged, and full persisted session equality holds. |
| R-04 omitted worker inputs under future defaults | PASS by admitted reconstruction | Worker omission uses persisted `4/1` and admitted memory values even when current builder defaults are simulated as `9/7`. |
| R-05 Control revision after cache population | PASS by authoritative rebuild | Next execution reads the revised digest, misses the old cache tuple, rebuilds from the authoritative plan, and the first model invocation uses role B rather than cached role A. |
| R-01/R-02 | PASS unchanged | Static workflow/prompt mismatch guards remain pre-effect. |
| R-06 | PASS unchanged | Static cross-runtime resume remains pre-decision and zero-pollution. |
| R-07 static + goal corruption | PASS unchanged | Corrupt workflow/digest paths fail closed before effects; goal queue path returns typed retry. |
| R-08 | PASS unchanged | Real QueueExecutionHost ignores semantic bait in queue metadata and executes admitted state. |

The final WP0 module passes all nine trajectories both normally and with
`--runxfail`; no R-03/R-04/R-05 XFAIL remains reachable.

## Tests added or strengthened

- `tests/runtime/test_goal_execution_binding.py`
  - public goal admission resolves the complete profile;
  - RuntimeSession JSON and SQLite round-trip preserve it exactly;
  - `metadata.runtime_overrides` is absent.
- `tests/runtime/test_execution_sot_wp0_red.py`
  - R-03 typed rejection and complete durable equality;
  - R-04 admitted-value reconstruction despite future default drift;
  - R-05 authoritative role revision/cache invalidation;
  - goal-corruption delivery is explicitly `NACK_RETRY`.
- `tests/runtime/test_worker_host.py`
  - resolved profile persistence and admitted worker reconstruction;
  - explicit mismatch has zero provider/bundle/durable effect;
  - authoritative store errors retry and cancellation propagates.
- Goal/Control/CLI unit tests now supply or assert the admitted profile directly;
  old `runtime_overrides` tests were replaced rather than kept as compatibility
  behavior.
- Goal repair tests require the pre-reservation binding read without requiring a
  resume when the Agent returns an empty plan delta.

## Commands and results

All Python commands used the worktree source explicitly because the shared Linux
virtual environment's editable install otherwise resolves the main repository.

```text
PYTHONPATH=src python -m pytest -q \
  tests/control/test_session_service.py \
  tests/orchestration/test_goal_session_state.py \
  tests/orchestration/test_goal_driven_runtime.py
72 passed in 7.19s

PYTHONPATH=src python -m pytest -q tests/runtime/test_worker_host.py
35 passed in 6.76s

PYTHONPATH=src python -m pytest -q tests/test_cli_runtime.py
62 passed in 9.57s

PYTHONPATH=src python -m pytest -q \
  tests/runtime/test_execution_sot_wp0_red.py \
  tests/runtime/test_goal_execution_binding.py \
  tests/orchestration/test_goal_repair_runtime.py
16 passed in 6.34s

PYTHONPATH=src python -m pytest -q --runxfail \
  tests/runtime/test_execution_sot_wp0_red.py
9 passed in 5.55s

PYTHONPATH=src python -m pytest -q <WP2 impact matrix>
317 passed in 154.78s

PYTHONPATH=src python -m ruff check src tests
All checks passed!

PYTHONPATH=src python -m mypy --strict <15 changed production files>
Success: no issues found in 15 source files

git diff --check
exit 0 (line-ending notices only)

PYTHONPATH=src python -m pytest -q
1011 passed, 1 failed in 54.64s
```

The sole full-suite failure is
`test_tracked_s1_audit_core_is_internally_valid`. The ordinary worktree/WSL run
reports 15 unavailable Git anchors. With the read-only main-repository Git
directory, the node reports 12 historical manifest digest mismatches; running
the same node in main reports the identical 12 mismatches (`7.61s` versus
`6.54s`). This is the already-recorded S1 historical/Windows-worktree baseline,
not a WP2 regression. No silent waiver was added and audit data was not changed.

## Agentic MAS review

Verdict: `root-cause execution-binding repair / Agent decision ownership preserved`.

- Agent planning remains the source of goal plan, roles, plan revisions, and
  adaptive continue/stop behavior. The binding code only records the resolved
  execution channel and decides match/use/reject before effects.
- Runtime assembly resolves inputs; Control alone persists and mutates
  `RuntimeSession`; goal orchestration authoritative-reads before cache use;
  `ExecutionHarness`, GateResult authorization, leases, and atomic Control commit
  remain on their accepted chain.
- Goal cache identity is derived from the existing session workflow/profile. It
  is not a protocol that tells an Agent how to plan, and it is not durable state.
- The repair closes the actual worker-default/cache authority leaks rather than
  detecting their symptoms after a model call or compensating through metadata.

## Forbidden-scope audit

No new RuntimeSession field, `runtime_overrides` fallback, compatibility shim,
queue semantic payload, second SoT, cache registry, manifest, routing DSL,
scheduler framework, provider FSM, PLAN-002 provider/result work, PLAN-001
Coordinator work, Debate choreography, audit-manifest repair, worktree creation,
commit, or push was performed.
