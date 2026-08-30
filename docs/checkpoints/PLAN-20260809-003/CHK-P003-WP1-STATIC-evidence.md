# CHK-P003-WP1-STATIC evidence — admitted static execution binding

- Plan: `PLAN-20260809-003`
- Slice: `WP1 — minimum binding substrate and static queued resume`
- Git anchor: `967af661504cb583e0465adfa1d9e04db653eea3`
- Status: implementation evidence only; checkpoint verdict belongs to the main agent
- Authorized repair: R-01, R-02, R-06 static direct resume, and static R-07 only

## Outcome

Static queued creation now admits one immutable effective-execution-profile value
inside the existing `RuntimeSession` SoT. Static queued resume either matches the
persisted workflow and external-prompt binding exactly or returns a typed worker
error before `OrchestratorAgent`, attempt/lease admission, model/tool/child effects,
GateResult, interaction, or session transition.

The profile constrains execution-affecting values already selected by the user or
Agent. It does not choose a workflow, strategy, next actor, completion, provider
route, or provider outcome.

## Production call edges

### Creation/admission

```text
hydramind.runtime.create_queued_session
  -> runtime_execution.create_queued_session
  -> runtime_queue.create_queued_session
  -> build_runtime_bundle(workflow_path)
       -> load_workflow_blueprint(workflow_path)
       -> PromptLibrary.from_yaml(adjacent prompts.yaml), or empty PromptLibrary
       -> PromptLibrary.canonical_identity()
       -> EffectiveExecutionProfile(external_prompt_identity=...)
       -> OrchestratorAgent(..., effective_execution_profile=profile)
  -> OrchestratorAgent.start_session
  -> SessionService.create_session
  -> session_lifecycle.create_runtime_session
  -> SessionStore.put(RuntimeSession)
```

Control remains the only writer. Orchestration/runtime composition supplies the
resolved admission input, while `SessionService` persists it in the same initial
session snapshot as the workflow blueprint and digest.

### Static queued resume

```text
hydramind.runtime.run_queued_session_once / run_queued_session_loop
  -> build_runtime_bundle(current workflow + current prompt library)
  -> QueueExecutionHost.run_once
  -> OrchestratorAgent.run_session
       -> _get_execution_session after every authoritative session read
       -> verify persisted blueprint hashes to persisted workflow_digest
       -> exact-match current blueprint to admitted blueprint
       -> require admitted effective_execution_profile
       -> exact-match current profile and its derived canonical identity
       -> recover/open attempt/invoke only after all checks pass

build_runtime_bundle(current workflow + current prompt library)
  -> OrchestratorAgent.resume_session(gate decision)
  -> _get_execution_session + the same binding validator
  -> Control.apply_decision only after all checks pass
```

`QueueExecutionHost` converts `StaticExecutionBindingError` to a
`WorkerRunResult(status="error", delivery_action=NACK_RETRY)`. Queue messages
continue to carry session identity only; no workflow or profile semantics were
added to queue metadata. `runtime_queue` contains no duplicate binding wrapper or
concrete Control service dependency.

## Durable model and sufficiency

The only new `RuntimeSession` field is:

```text
effective_execution_profile: EffectiveExecutionProfile | None
```

`EffectiveExecutionProfile` is a frozen, strict, extra-forbidden typed value. Its
schema is limited to the WP0 RED-proven universe: external prompt identity,
resolved episodic/agent-memory booleans, memory store kind/path, max tool rounds,
and max auto repairs. WP1 wires only `external_prompt_identity`; the other values
remain unset until the separately gated goal repair.

`canonical_identity` is computed from canonical JSON and is absent from
`model_dump()`. There is no independent profile digest field, metadata patch,
registry, manifest, migration service, or second store. Typed-model, RuntimeSession
JSON, and SQLite round-trip tests preserve the same profile value and derived
identity. Empty and populated prompt libraries both have stable identities;
mapping order does not affect the identity and prompt content changes do.

## R requirement matrix

| Requirement | WP1 result | Executable evidence |
|---|---|---|
| R-01 workflow A session resumed with workflow B | PASS by pre-effect rejection | Public queued API returns error/NACK, makes zero provider calls, and preserves the durable fingerprint. |
| R-02 unchanged workflow digest with prompt A→B | PASS by pre-effect rejection | Canonical prompt-profile mismatch is detected before the first model invocation. |
| R-03 goal worker override | Remains RED | Explicit XFAIL/default and ordinary failure with `--runxfail`. |
| R-04 goal default drift | Remains RED | Explicit XFAIL/default and ordinary failure with `--runxfail`. |
| R-05 stale goal cache | Remains RED | Explicit XFAIL/default and ordinary failure with `--runxfail`. |
| R-06 cross-runtime direct resume | PASS by pre-decision rejection | The same typed validator runs before `Control.apply_decision`; provider calls remain zero and both the durable fingerprint and full RuntimeSession remain equal. |
| R-07 static corrupt blueprint/digest | PASS by pre-effect rejection | Public queued worker returns error/NACK with zero durable/effect pollution. |
| R-07 goal corruption guard | PASS unchanged | Existing fresh goal recovery guard remains green. |
| R-08 queue metadata semantic bait | PASS unchanged | Real `QueueExecutionHost` still executes admitted A; metadata supplies no semantics. |

The zero-pollution fingerprint covers session/node status, attempt status and
identity, lease mode/token/owner/heartbeat/expiry, admitted outcome, committed
gate result, transition authorizations, gate result/decision identity, tool
executions, effect requests, durable interactions, interaction-log identities,
and committed terminal session transition. Missing-profile rejection additionally
compares the complete reloaded `RuntimeSession` to its pre-dispatch value.

## Tests added or strengthened

- `tests/control/test_execution_profile.py`
  - immutable derived identity;
  - exactly one profile field/no profile-digest field;
  - RuntimeSession JSON and SQLite round-trip.
- `tests/orchestration/test_prompts.py`
  - empty-library stability;
  - YAML/mapping-order independence;
  - content-change sensitivity.
- `tests/runtime/test_static_execution_binding.py`
  - exact admitted static binding succeeds;
  - missing binding fails closed with error/NACK, zero provider calls, and full
    session equality.
- `tests/runtime/test_execution_sot_wp0_red.py`
  - R-01/R-02/static R-07 rejection branches now require `NACK_RETRY` in addition
    to zero model calls and the full durable fingerprint.

## Commands and results

All Python commands used the worktree source explicitly because the shared Linux
virtual environment's editable install otherwise resolves the main repository:

```text
PYTHONPATH=src python -m pytest -q \
  tests/control/test_execution_profile.py \
  tests/orchestration/test_prompts.py \
  tests/runtime/test_static_execution_binding.py \
  tests/runtime/test_execution_sot_wp0_red.py
19 passed, 3 xfailed in 13.73s

PYTHONPATH=src python -m pytest -q tests/runtime/test_execution_sot_wp0_red.py
6 passed, 3 xfailed in 10.87s

PYTHONPATH=src python -m pytest -q --runxfail \
  tests/runtime/test_execution_sot_wp0_red.py
3 failed, 6 passed in 11.15s
# Expected scope-isolation RED: only R-03 through R-05 fail.

PYTHONPATH=src python -m pytest -q --runxfail \
  tests/runtime/test_execution_sot_wp0_red.py::test_r01_static_resume_cannot_execute_current_workflow_b \
  tests/runtime/test_execution_sot_wp0_red.py::test_r02_static_resume_cannot_execute_changed_external_prompt \
  tests/runtime/test_execution_sot_wp0_red.py::test_r06_cross_runtime_resume_preserves_prior_facts_and_semantics \
  tests/runtime/test_execution_sot_wp0_red.py::test_r07_static_corrupt_digest_rejects_without_durable_pollution
4 passed in 6.92s

PYTHONPATH=src python -m pytest -q \
  tests/control/test_session_service.py \
  tests/control/test_sqlite_session_store.py \
  tests/control/test_execution_profile.py \
  tests/orchestration/test_agent.py \
  tests/orchestration/test_prompts.py \
  tests/runtime/test_worker_host.py \
  tests/runtime/test_queue_idempotency.py \
  tests/runtime/test_static_execution_binding.py \
  tests/contract/test_architecture_invariants.py \
  tests/contract/test_public_api_snapshot.py
217 passed in 29.09s

PYTHONPATH=src python -m pytest -q \
  tests/contract/test_architecture_invariants.py::test_runtime_queue_delegates_goal_orchestrator_reconstruction
1 passed in 0.89s

PYTHONPATH=src python -m ruff check <changed production and test files>
All checks passed!

PYTHONPATH=src python -m mypy --strict \
  src/hydramind/control/models.py \
  src/hydramind/control/session_lifecycle.py \
  src/hydramind/control/session_service.py \
  src/hydramind/orchestration/__init__.py \
  src/hydramind/orchestration/agent.py \
  src/hydramind/orchestration/prompts.py \
  src/hydramind/runtime_bundle.py \
  src/hydramind/runtime_queue.py
Success: no issues found in 8 source files

git diff --check
exit 0
```

The main agent also ran the full suite for the checkpoint:

```text
PYTHONPATH=src python -m pytest -q
1008 passed, 3 xfailed, 1 failed in 66.83s
```

The sole failure was
`test_tracked_s1_audit_core_is_internally_valid`. The first worktree/WSL run
reported 15 unavailable Git anchors because WSL cannot resolve the Windows
worktree gitdir pointer. Pointing the read-only check at the main repository's
Git directory reduced the result to 12 historical manifest-digest mismatches;
running that same node in the main repository produced the identical 12
mismatches. This is a pre-existing Windows checkout/historical audit baseline,
not a WP1 regression. The audit data and test were not modified. No commit or
push was performed.

## Agentic MAS review

Verdict: `root-cause repair for the static binding seam / WP2 defects deliberately remain`.

- Decision ownership is unchanged: Agent/user configuration supplies prompts and
  workflow; the profile only records their effective admission identity.
- Layer ownership is preserved: Control persists `RuntimeSession`; the
  `OrchestratorAgent` reads and validates its admitted/current execution view;
  Orchestration executes only after a match;
  `ExecutionHarness`, GateResult authorization, and atomic Control commit are
  untouched.
- `runtime_queue` still delegates directly to `bundle.agent`; no concrete
  `SessionService`, binding wrapper, or duplicated validator leaks into the queue
  layer.
- The repair addresses the production authority leak rather than detecting a
  model call after the fact. It adds no protocol-driven planning or generalized
  scheduling substrate.

## Forbidden scope audit

No R-03–R-05 goal worker/cache repair, PLAN-002 provider/result work, PLAN-001
Coordinator work, Debate choreography, queue semantic payload, provider FSM,
registry, manifest, routing DSL, scheduler framework, outbox, second durable SoT,
worktree creation, commit, or push was performed.
