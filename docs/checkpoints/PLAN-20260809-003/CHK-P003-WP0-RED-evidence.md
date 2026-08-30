# CHK-P003-WP0-RED evidence — production execution SoT

- Plan: `PLAN-20260809-003`
- Slice: `WP0 — production failure traces and minimum durable binding decision`
- Git anchor: `967af661504cb583e0465adfa1d9e04db653eea3`
- Status: evidence only; no checkpoint verdict and no WP1/WP2 authority
- Production diff: none (`src/` untouched)

## Production call-path map

### Static queued creation and resume

```text
hydramind.runtime.create_queued_session
  -> runtime_execution.create_queued_session
  -> runtime_queue.create_queued_session
  -> build_runtime_bundle(current workflow_path)
       -> load current workflow.yaml
       -> load adjacent current prompts.yaml
       -> build current tool/runtime dependencies
       -> construct OrchestratorAgent(current graph/context)
  -> OrchestratorAgent.start_session
  -> Control/SessionService atomically persists RuntimeSession blueprint + digest

hydramind.runtime.run_queued_session_once
  -> runtime_execution.run_queued_session_once
  -> runtime_queue.run_queued_session_once
  -> build_runtime_bundle(current workflow_path)        # second authority today
  -> transient QueueExecutionHost.run_once(session_id)
  -> OrchestratorAgent.run_session
       -> Control loads persisted RuntimeSession
       -> current _graph.ready_nodes(session)
       -> current _workflow.node_spec(node_key)
       -> Control opens NodeAttempt / grants lease
       -> current AgentPromptContextBuilder invokes model/tool/child harness
       -> GateResult + Control commit remain authoritative downstream
```

### Goal queued creation and resume

```text
hydramind.runtime.create_queued_goal_session
  -> ModelGoalPlanner produces plan
  -> typed goal admission
  -> Control persists workflow blueprint + digest
  -> metadata.runtime_overrides stores only non-default patch values

hydramind.runtime.run_queued_goal_session_once
  -> QueuedGoalSessionOrchestrator.run_session
  -> load metadata.runtime_overrides
  -> OR/worker-precedence merge current flags with persisted patch
  -> build_goal_runtime_bundle(effective current merge)
  -> GoalDrivenOrchestratorAgent._agent_for_session
       -> cache hit keyed only by session_id, or
       -> recover persisted plan and validate blueprint/digest on fresh miss
  -> OrchestratorAgent / ExecutionHarness / Control path
```

This map confirms the decision-owner violation is admission-after runtime
composition. The binding mechanism must reconstruct or exact-match/reject; it
must not decide Agent strategy, goal plan, next actor, provider outcome, or gate
verdict.

## Executable evidence

Module: `tests/runtime/test_execution_sot_wp0_red.py`

Known defects call `pytest.xfail` only after the exact forbidden trajectory and
durable side effects have been observed. `--runxfail` continues into the desired
assertion, exposing ordinary failures.

| Nodeid | Current result | Observed production fact |
|---|---|---|
| `test_r01_static_resume_cannot_execute_current_workflow_b` | XFAIL / FAIL with `--runxfail` | persisted role/config A executes current role B and `SYSTEM_B` |
| `test_r02_static_resume_cannot_execute_changed_external_prompt` | XFAIL / FAIL | workflow digest stays unchanged while the first model call uses `PROMPT_B` |
| `test_r03_goal_worker_cannot_override_admitted_runtime_profile` | XFAIL / FAIL | worker memory booleans/path, tool-round budget, and repair budget replace or OR-merge admitted values |
| `test_r04_omitted_goal_defaults_cannot_drift_on_restart` | XFAIL / FAIL | omitted values have no durable effective form; a simulated later builder default (delegating to the real builder) changes execution inputs and reaches the model |
| `test_r05_goal_cache_cannot_execute_pre_revision_agent` | XFAIL / FAIL | external Control revision admits role B but session-id-only cache executes role A |
| `test_r06_cross_runtime_resume_preserves_prior_facts_and_semantics` | XFAIL / FAIL | after a real model effect and durable gate halt, runtime B commits the approval and executes finisher B |
| `test_r07_static_corrupt_digest_rejects_without_durable_pollution` | XFAIL / FAIL | static worker opens a leased attempt and invokes the model despite persisted blueprint/digest corruption |
| `test_r07_goal_corrupt_digest_guard_is_already_pre_effect` | PASS | fresh goal recovery rejects corrupt authoritative digest with zero model/attempt/lease/gate/interaction pollution |
| `test_r08_queue_metadata_cannot_supply_execution_semantics` | PASS | real `QueueExecutionHost` ignores workflow/prompt/profile-like delivery metadata and executes A |

The stable durable fingerprint covers session/node status, attempt identity and
status, lease mode/token/owner/heartbeat/expiry, admitted outcome, committed gate
result, transition authorization, gate result/decision identity, tool effects,
effect requests, durable interactions, interaction-log identities, and terminal
session-transition identity. It deliberately excludes `updated_at` noise.

## Commands and results

```text
python -m pytest tests/runtime/test_execution_sot_wp0_red.py -q
2 passed, 7 xfailed

python -m pytest tests/runtime/test_execution_sot_wp0_red.py -q --runxfail
7 failed, 2 passed

python -m pytest tests/runtime/test_execution_sot_wp0_red.py --collect-only -q
9 tests collected

python -m ruff check tests/runtime/test_execution_sot_wp0_red.py
All checks passed!
```

## Durable-sufficiency decision

### Reuse without replacement

- `RuntimeSession.workflow_blueprint` already contains admitted topology, role,
  dependencies, node config, gate policy, declared tools, and goal-plan projection.
- `RuntimeSession.workflow_digest` already supplies canonical identity for that
  blueprint. R-07 goal proves existing fresh recovery validation is reusable.
- Control revision and SQLite CAS persistence remain the sole durable mutation
  path. R-05 proves the revision is correct; only cache observation is wrong.
- `NodeAttempt`, leases, recursive `ExecutionHarness`, `GateResult`, transition
  authorization, and atomic Control commit remain intact and must not be rewritten.
- `QueueMessage.session_id` remains sufficient. R-08 proves semantic delivery
  metadata is neither necessary nor legitimate.

### Proven minimum gap

The existing durable facts are not sufficient for the whole execution binding:

1. R-02 proves external prompt identity is outside the workflow digest.
2. R-03 proves `metadata.runtime_overrides` is a worker-mergeable patch, not an
   immutable effective value. The proven scope is episodic/agent-memory
   enablement, memory store kind/path, max tool rounds, and max auto-repairs.
3. R-04 proves omitted values must be resolved once before admission; absence
   cannot mean “use this process's current default.”
4. R-05 proves cache reuse must include authoritative workflow/profile identity;
   this needs no additional durable registry because workflow digest already exists.

The minimum schema concept, if WP1 is later authorized, is one typed immutable
effective-execution-profile value inside the existing `RuntimeSession` SoT. Its
canonical identity must include only the RED-proven resolved runtime values and
external prompt identity. A digest is derived from this value; it is not a
second store or independently mutable ledger. This WP0 evidence does not select
the final field name or authorize schema implementation.

No RED currently justifies adding live-tool policy, provider route, arbitrary CLI
arguments, a workflow registry, release manifest, routing DSL, scheduler, outbox,
provider FSM, migration platform, or second durable state. Provider result truth
and retry/repair accounting semantics remain PLAN-002; Coordinator/Worker adaptive
governance remains PLAN-001; Debate remains deferred and disconnected.

## Agentic MAS review verdict

`root-cause architecture deviation / reusable substrate with invalid resume boundary`

The RED suite protects decision ownership rather than a protocol-driven MAS:
Agent/user choices remain the source of plan and strategy; typed persistence,
matching, replay, and rejection are only execution channels and boundary guards.
The smallest future repair is to make runtime composition consume the admitted
view or fail closed before any new durable/effect fact.
