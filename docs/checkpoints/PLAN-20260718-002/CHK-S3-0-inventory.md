# CHK-S3-0 — outcome-to-mutation inventory

- Plan: `PLAN-20260718-002-S3`
- Checkpoint: `CHK-S3-0 outcome-to-mutation-inventory`
- Base / rollback point: `d712e4c594fce9541ea0cd68490fd74d2a7371ae`
- Worktree HEAD while inventorying: `d712e4c594fce9541ea0cd68490fd74d2a7371ae`
- Ancestry: `git merge-base --is-ancestor d712e4c... HEAD` -> exit `0`
- Scope: WP0 only. Production code is unchanged. Five focused RED tests were added; WP1+ is not implemented here.
- WP0 verdict: **inventory complete; implementation is NO-GO until it follows this owner/mutation map.** The current production path does not satisfy C-01/C-10 or O-04.

## 1. Decision ownership used by this inventory

| Fact / decision | Legitimate owner | Current owner / problem |
|---|---|---|
| Execute an episode and propose one node transition | ExecutionHarness | Harness does this, but Orchestration discards the complete outcome. |
| Classify verifier proof and attach provenance | Verifier | `VerifierResult.passed: bool` plus free `detail` cannot prove coverage/provenance. |
| Aggregate all applicable evaluator results and authorize/halt one proposal | Gate | `GateRegistry` returns one mutable `Gate`; absent/skip is treated like authorization. |
| Decide DAG exhaustion and propose session terminal transition | Orchestrator | Orchestrator decides correctly, then bypasses typed proposal/GateResult and calls direct completion. |
| Validate authoritative session/node/execution/lease/harness/effect identity | Control admission | Validation is split and happens after some durable writes; harness and no-lease identities are not authoritative facts. |
| Atomically commit accepted outcome, GateResult/decision and node/session transition | Control + SessionService | Current apply path performs multiple independent `put()` operations. |
| Emit trace/observer projections | Observer after commit | Some node-execution events are emitted before the corresponding store put. |

Architecture verdict: **partial/symptom architecture, not a root-cause closure**. The type names exist, but ownership is severed between proposal, proof, authorization and commit.

## 2. Production entry/caller graph

### 2.1 Workflow, goal and worker entries

1. Local workflow: `runtime_execution.py:59-89 run_workflow_file` -> `runtime_bundle.py:166-229 build_runtime_bundle` -> `runtime_control.py:46-64 build_workflow_control_runtime` -> `agent.py:211-358 OrchestratorAgent.run_session`.
2. Goal: `runtime_bundle.py:119-163 build_goal_runtime_bundle` -> `goal_agent.py:118-135 GoalDrivenOrchestratorAgent.run_session` -> `goal_agent_factory.py:80-98 GoalAgentFactory.build` -> `OrchestratorAgent.run_session`.
3. Queue worker: `runtime_worker.py:151-196 QueueExecutionHost.run_once` -> workflow agent or `runtime_queue_goal.py:140-204 QueuedGoalSessionOrchestrator.run_session` -> the same agent path. Worker identity/TTL are passed at `runtime_worker.py:168-173`.
4. Queued workflow construction is at `runtime_queue.py:251-276`, one-shot at `279-309`, and loop at `312-350`.

Harness reachability RED:

- Local workflow exposes `execution_harness_factory` at `runtime_bundle.py:178,219`.
- Queued workflow functions `runtime_queue.py:251-350` do not accept or forward that factory.
- Goal construction at `goal_agent_factory.py:80-98` always constructs the default Harness, and goal bundle/queue surfaces do not expose a factory.
- Therefore C-09's “goal/worker + both Harnesses use one production path” is currently false even before admission semantics are considered.

### 2.2 Harness production and loss boundary

- Default Harness: `execution_harness.py:569-595 HydraMindExecutionHarness.run_episode`.
- Explicit-submit Harness: dispatch `explicit_submit_execution_harness.py:87-93`; team outcome `95-136`; submit outcome `301-325`; failure outcome `428-453`.
- Canonical current outcome fields: `execution_harness.py:501-525 ExecutionEpisodeOutcome`.
- `agent.py:394-423 OrchestratorAgent._invoke_for_node` obtains the complete outcome at line 422 and immediately returns `outcome.report` at line 423.
- `agent_execution.py:33,46-76` types the heartbeat wrapper as `Awaitable[AgentReport]`, making the lossy projection structural rather than incidental.
- Harness exceptions are converted at `agent.py:323-340` to a fresh `AgentReport(error=...)`, losing typed failure, proposal, model/tool/verifier/trace evidence and recovery signals.

Evidence incompleteness before the loss boundary:

- Default Harness fills `verifier_evidence` and proposal/recovery only (`execution_harness.py:588-595`); model/tool/trace evidence remain empty.
- `ToolCallEvidence` has no `effect_request_id` (`execution_harness.py:442-450`).
- `ToolResultBlock` also has no effect reference (`harness/base.py:64-71`). The ID is flattened only into trace metadata at `agent_tools.py:376-402`.
- Explicit-submit team outcome does not populate tool evidence (`explicit_submit_execution_harness.py:125-136`); submit-loop evidence still cannot reference Control's authoritative effect request.

## 3. Current node trajectory and durable mutation order

### 3.1 Before Harness execution

`agent.py:275-343 OrchestratorAgent.run_session` currently performs:

1. `agent.py:290-294` -> `control_plane.py:104-131 open_node_execution`.
2. The Control call independently persists session RUNNING, node RUNNING, then a RUNNING `NodeAttempt` (`session_service.py:181-182,339-345,462-501`).
3. Optional worker lease is persisted at `agent.py:297-304` -> `session_service.py:1022-1052`; heartbeat/assert/release are `1054-1122`.
4. Harness selection is only an observer trace at `agent.py:414-420`; it is not an authoritative attempt fact.

`NodeAttempt` at `control/models.py:241-261` has neither `harness_id` nor explicit `lease_mode`. The report self-declares harness/execution/trace/lease at `control/models.py:390-418`. Lease mode is inferred from the presence of lease metadata at `control_reports.py:171-197`; a legitimate local no-lease execution and missing lease registration are indistinguishable.

Required post-WP1 order: one execution-opening mutation must pre-register authoritative `execution_id`, selected `harness_id`, trace and explicit `LEASED`/`NO_LEASE` mode before invocation. Outcome self-reports may only be compared with that record.

### 3.2 Report consumption before authorization

`control_reports.py:74-169 ReportDecisionExecutor.open_runtime_decision` currently does:

1. session/node auto-transitions and separate puts (`79-99`);
2. limited inferred lease validation (`99,171-197`);
3. optional attempt creation (`112-118`);
4. durable report consumption (`119` -> `session_service.py:1267-1288`);
5. only then gate evaluation (`125`);
6. missing gate, all-skipped evaluators, or PASS fall through to caller/default apply derivation (`158-169`).

`SessionService.consume_agent_report` is also a public telemetry mutation bypass (`session_service.py:1267-1288`). If `execution_id` does not locate a running attempt, it silently creates another RUNNING attempt at `1277-1283`. An unleased execution A plus report B therefore pollutes the session before any canonical admission.

Required post-WP1/WP3 order: read zero-pollution snapshot -> validate the entire frozen outcome envelope and authoritative identities/effect refs -> evaluate proof/gate -> commit accepted outcome + authorization + transition once. `consume_agent_report` must not remain a public alternate write path.

### 3.3 ApplyIntent mutation matrix

| Intent | Current durable order | Partial-commit window | Required owner/order |
|---|---|---|---|
| PAUSE | `control_apply.py:36-51`: record gate -> release lease -> node PENDING_GATE -> session WAITING_GATE | Four separate mutations; any later failure leaves an incoherent prefix. | Control validates outcome/GateResult once; SessionService commits accepted outcome, gate, attempt/node/session halt together. |
| FAIL | `control_apply.py:61-66`: fail node -> fail session | Node can be FAILED while session remains RUNNING. `fail_session` itself performs FAILED put then error put (`session_service.py:199-203`). | One safety-halt GateResult/authorization and one store commit for attempt/node/session failure. |
| REQUEUE | `control_apply.py:77-85`: session RESUMING -> abort/requeue node -> session RUNNING | Intermediate RESUMING or aborted node can persist alone. | Typed requeue proposal + GateResult, one commit. |
| COMPLETE | `control_apply.py:95-106`: optional session RESUMING -> complete attempt/node -> session RUNNING | Output/node transition can commit without the authorization fact. | PASS/policy-backed NO_GATE_REQUIRED bound to the exact outcome, one commit. |

Caller-controlled authority is currently possible because:

- `ApplyIntent.authorization` is an arbitrary dict (`control/models.py:484-609`).
- `default_apply_deriver` creates COMPLETE with its own string source (`control_reports.py:40-55`).
- `coerce_apply_intent` fills missing node, gate and authorization (`control_apply.py:153-170`).
- Direct custom derivers are demonstrated at `tests/control/test_control_plane.py:521-550` (line numbers after WP0 RED insertion).

## 4. Gate, verifier and decision trajectories

### 4.1 Verifier and Gate evaluation

- `VerifierResult` at `control/models.py:125-135` contains name/bool/score/refs/free detail, but no canonical `PROVEN/FAILED/NOT_PROVEN/DEGRADED`, evaluator profile, task/quality-contract digest/ref, or semantic provider/model/usage/trace provenance.
- Verifier runners may no-op when contract/artifact/config is missing: `verification.py:78-100`, `127-151`, `210-229`.
- Semantic call/parse failure becomes `passed=False` plus `detail['degraded']` at `verification_semantic.py:30-52`; degraded is not a first-class proof status.
- `VerifierFeedbackEvaluator` returns `None` for empty results (`gating/evaluators/verifier_feedback.py:42-79`).
- `GateRegistry.to_gate_fn` (`gating/base.py:88-122`) returns only the first PASS or first halt. Earlier PASS/evidence is discarded when a later halt wins, and no result proves which applicable evaluators were skipped/missing.
- Workflow runtime explicitly installs `gate_fn=None` if no `gates.py` exists (`runtime_control.py:46-63`). The missing callable then falls through to default COMPLETE.

Required WP2 owner boundary: Verifier emits provenance-complete evidence only; immutable `GateResult` binds the exact proposal, persisted gate policy/contract and *all* applicable evaluator results. A missing callable/runner/result or all-skip is NOT_PROVEN, never implicit PASS or NO_GATE_REQUIRED.

### 4.2 GateDecision-before-apply

Current order:

1. `control_gate_decisions.py:25-30 GateDecisionExecutor.apply_decision` calls `SessionService.apply_gate_decision`.
2. `session_gates.py:53-73` writes `gate.decision` and changes the node to APPROVED/NEEDS_REVISION/FAILED.
3. `session_service.py:1155-1174` persists and emits that decision.
4. Only afterward does `control_gate_decisions.py:31-33` derive/apply a second intent.

If step 4 fails, the decision and intermediate node status are durable. The focused RED test below proves this. Required WP3 order: validate immutable GateResult + independent GateDecision + pending state + exact proposal before mutation, then commit decision/authorization/transition once; duplicate identical decision is idempotent and any conflicting/stale/cross-binding decision is zero-pollution.

### 4.3 Auto-repair authorization laundering

- `goal_repair_runtime.py:78-105 maybe_auto_repair` reserves budget, applies a non-empty `PlanDelta`, then resumes the old gate.
- `repair_decision_for_delta` at `120-152`, together with `goal_repair.py:33-46`, can convert required-tool feedback plus any qualifying non-empty delta into `DecisionAction.APPROVE`.
- Existing test `tests/orchestration/test_goal_repair_runtime.py:89-139` explicitly blesses this conversion and returns COMPLETE without a new execution/verifier result/GateResult.

Required WP2/WP3 semantics: a PlanDelta may replan/requeue only. Old failed proof remains failed; success requires a new execution occurrence, new evidence and new GateResult. Typed manual override, if retained, must not rewrite quality proof.

## 5. Session terminal and event-order bypasses

### 5.1 DAG exhausted direct completion

`agent.py:275-285` directly calls `ControlPlane.record_session_complete`. That method (`control_plane.py:524-550`) accepts only optional summary and calls `SessionService.complete_session`; it consumes no typed session proposal or GateResult. `complete_session` performs terminal put followed by an optional summary put (`session_service.py:190-197`). Existing tests that bless the bypass include:

- `tests/control/test_control_plane.py:82-108 test_node_apply_records_completion_without_completing_session`;
- `tests/gating/test_integration_with_control_plane.py:46-102`;
- direct service terminal calls in `tests/control/test_session_service.py:182`, `tests/control/test_sqlite_session_store.py:31`, and `tests/observability/test_session_service_emits.py:53,75`.

Required WP3 order: DAG exhaustion produces a typed session proposal bound to workflow version/digest and committed node outcomes; GateResult authorizes it; SessionService commits proposal/result/session terminal/summary once.

### 5.2 node FAIL -> session FAIL and pre-commit observer projection

- Node-to-session failure is a deterministic two-step escalation at `control_apply.py:61-66`.
- `fail_node` emits `node_execution_failed` before its store put (`session_service.py:387-411`, event at `399-405`, put at `406`).
- `complete_node` similarly emits `node_execution_completed` before its store put (`session_service.py:360-385`, event at `372-378`, put at `379`).
- `complete_session` and `fail_session` each use two puts (`session_service.py:190-203`).

These are S3 single-store atomicity violations, not S5 outbox/reconciliation work: an observer can see an uncommitted fact, and a failed second put can leave a terminal status without summary/error. S5 may later make projections crash-convergent, but S3 must first make the Control SoT mutation atomic and emit only after successful commit.

## 6. Effect request trajectory

The S2B authoritative path is sound but disconnected from the episode envelope:

1. `agent_tools.py:227-237` -> `control_plane.py:182-207` -> `session_service.py:552-582` persists PREPARED.
2. `agent_tools.py:245-253` -> `control_plane.py:209-228` -> `session_service.py:584-607` persists DISPATCHED and durable `ToolExecution`.
3. `agent_tools.py:281-296` -> `control_plane.py:230-257` -> `session_service.py:609-640` atomically terminates request/tool projection.
4. `ToolExecution.effect_request_id` is authoritative (`control/models.py:186-204`); expired execution recovery marks DISPATCHED requests UNKNOWN (`session_service.py:503-550`).

Admission currently cannot cite that fact because `ToolCallEvidence` lacks `effect_request_id` and the complete outcome is dropped. WP1 must reference request history by opaque ID and validate session/node/execution/status/intent binding. FAILED/UNKNOWN/missing/cross-execution cannot satisfy required success; pure-model/no-side-effect episodes must not fabricate an ID.

## 7. Direct caller/test inventory that migrations must cover

- Control/report/apply: `tests/control/test_control_plane.py` (node/session terminal, lease, effects, pause/pass/block, decision, error, custom deriver, report persistence).
- SessionService direct mutations: `tests/control/test_session_service.py:168-223,302,790-910`; effect identity/recovery: `tests/control/test_effect_request_identity.py:51-451`.
- Gate production: `tests/gating/test_integration_with_control_plane.py:46-201`; verifier gate: `tests/gating/test_verifier_feedback_evaluator.py:39-279`; gate aggregation: `tests/gating/test_gate_contract.py:73-166`.
- Real assembly: `tests/runtime/test_runtime_control.py:30-137`; worker/lease/goal production: `tests/runtime/test_worker_host.py:566-1252`.
- Orchestration production/terminal/error: `tests/orchestration/test_agent.py:140-279,432-450`; both Harnesses: `tests/orchestration/test_execution_harness.py:300-676`; effect path: `tests/orchestration/test_effect_request_execution.py:53-464`.
- Decision/repair: `tests/orchestration/test_goal_repair_runtime.py:43-302`; goal runtime: `tests/orchestration/test_goal_driven_runtime.py`.
- Observer ordering: `tests/observability/test_session_service_emits.py:49-162`.
- Architecture invariants/direct bypass allowlist: `tests/contract/test_architecture_invariants.py:263-279,620,1550`.

Any legacy test that asserts implicit completion, direct session terminal, caller-filled authorization or PlanDelta->APPROVE must be migrated to the target contract rather than preserved with a compatibility shim.

## 8. Focused RED evidence (2026-07-20)

Command (exit `1`, expected in WP0):

```text
D:\code\agent\framework\HydraMind-s2b-effect-identity\.venv\Scripts\python.exe -m pytest -q tests/orchestration/test_execution_harness.py::test_s3_red_orchestrator_preserves_complete_episode_outcome tests/control/test_control_plane.py::test_s3_red_missing_gate_cannot_implicitly_complete_node tests/control/test_control_plane.py::test_s3_red_gate_decision_and_transition_are_one_commit
```

Raw summary:

```text
FFF                                                                      [100%]
FAILED tests/orchestration/test_execution_harness.py::test_s3_red_orchestrator_preserves_complete_episode_outcome
  candidate is AgentReport, not ExecutionEpisodeOutcome
FAILED tests/control/test_control_plane.py::test_s3_red_missing_gate_cannot_implicitly_complete_node
  stored.nodes["only"].status is NodeStatus.COMPLETED
FAILED tests/control/test_control_plane.py::test_s3_red_gate_decision_and_transition_are_one_commit
  injected apply failure leaves node status APPROVED, gate.decision and updated_at changed
3 failed in 1.32s
```

Persistent RED tests:

- `tests/orchestration/test_execution_harness.py:337-365`
- `tests/control/test_control_plane.py:112-127`
- `tests/control/test_control_plane.py:test_s3_red_required_verifier_without_provenance_is_non_authorizing`
- `tests/control/test_control_plane.py:test_s3_red_gate_decision_and_transition_are_one_commit`
- `tests/control/test_control_plane.py:test_s3_red_unleased_execution_mismatch_is_zero_pollution`

Independent WP0 review requested two additional executable trajectories. Command:

```text
D:\code\agent\framework\HydraMind-s2b-effect-identity\.venv\Scripts\python.exe -m pytest -q tests/control/test_control_plane.py::test_s3_red_unleased_execution_mismatch_is_zero_pollution tests/control/test_control_plane.py::test_s3_red_required_verifier_without_provenance_is_non_authorizing
```

Result: exit `1`, `FF`, `2 failed in 1.22s`; the main executor independently reproduced the same two failures in `1.12s`.

```text
FAILED tests/control/test_control_plane.py::test_s3_red_unleased_execution_mismatch_is_zero_pollution
  version 4 -> 6; a second RUNNING attempt was created and the node advanced RUNNING -> COMPLETED
FAILED tests/control/test_control_plane.py::test_s3_red_required_verifier_without_provenance_is_non_authorizing
  GateRegistry/VerifierFeedbackEvaluator treated passed=True + degraded=True + missing provenance as PASS;
  Control marked the required-verifier node COMPLETED
```

The first trajectory proves that unleased mode is currently fail-open for execution identity, not merely missing an explicit enum. The second proves the defect on the real GateRegistry -> ControlPlane -> SessionService production seam, rather than in an evaluator helper. WP1/WP2 must make both non-authorizing before any new mutation.

Additional required RED matrix for WP1-WP3, derived from the inventory (not claimed executed by WP0):

1. unleased execution A + report/outcome execution B -> version/attempt/gate/node/session unchanged;
2. mismatched authoritative harness, leased missing/wrong/stale token, and explicit NO_LEASE -> reject/reject/reject/accept before new mutation;
3. effect request missing/FAILED/UNKNOWN/cross-execution/intent mismatch -> non-authorizing; valid recovered success history remains evaluable;
4. store put failure -> no observer projection; FAIL second-step failure -> no node FAILED/session RUNNING split;
5. duplicate/conflicting/stale/cross-binding GateDecision -> idempotent or zero-pollution as applicable;
6. queued workflow and goal worker can select ExplicitSubmit and reach the same admission path;
7. non-empty PlanDelta alone never approves; a new execution/evidence/GateResult is observed;
8. earlier PASS + later halt preserves all evaluator results while halt wins;
9. direct session completion and `consume_agent_report` alternate mutation become unreachable;
10. default and ExplicitSubmit Harnesses carry the same identity/effect/proof envelope; actual action with NOT_COLLECTED is non-authorizing.

## 9. Baseline inherited by S3 (not all green)

The owner reproduced the base before WP0 edits with:

```text
...\.venv\Scripts\python.exe -m pytest -q
...\.venv\Scripts\ruff.exe check .
...\.venv\Scripts\mypy.exe --strict src
```

Result: **917 passed plus 7 known failures**, ruff pass, mypy strict pass over 146 source files. This is explicitly not an all-green baseline. Known failing nodeids:

1. `tests/contract/test_s1_audit_core.py::test_tracked_s1_audit_core_is_internally_valid`
2. `tests/test_cli_runtime.py::test_cli_goal_runs_approved_process_for_expected_artifact`
3. `tests/test_cli_runtime.py::test_cli_worker_goal_once_runs_approved_process_for_expected_artifact`
4. `tests/test_p0_acceptance_script.py::test_local_acceptance_uses_enqueued_session_id`
5. `tests/test_p0_acceptance_script.py::test_full_acceptance_runs_live_steps_and_gate`
6. `tests/test_p0_acceptance_script.py::test_full_acceptance_skips_live_steps_when_env_preflight_fails`
7. `tests/tools/test_registry_and_runner.py::test_process_run_executes_allowlisted_command_under_artifact_root`

WP0 records this as inherited owner evidence; no nonexistent raw-output file is cited. WP4 must persist fresh base/head command output and explain every delta.

## 10. WP1 entry and kill conditions

WP1 may begin only from this map and must preserve the five focused RED tests as failures until the corresponding root contract is implemented. Its first admissible change is the canonical shared outcome/admission contract plus authoritative execution-opening identity; it must not begin by adding a `GateResult` name shell or another dict adapter.

Kill/stop conditions:

- Control imports an Orchestration implementation module to consume the outcome;
- adapter/normalizer fills missing proposal/evidence/authorization semantics;
- any production caller can still reach `AgentReport -> default COMPLETE`, direct session terminal, public telemetry mutation, or a second Harness-specific Control path;
- existing multi-put apply order merely gains more prechecks instead of converging on one SessionService commit;
- queued/goal harness reachability, explicit no-lease identity, effect refs or session terminal are deferred as “details” despite being required C-01/C-09 paths;
- event-before-put or fail/terminal double-put is deferred to S5.

The smallest root repair is therefore fixed: **freeze full typed proposal + authoritative attempt identity first (WP1), freeze proof/GateResult authority second (WP2), then replace every node/session transition with a single validated Control commit and delete all legacy bypasses (WP3).**
