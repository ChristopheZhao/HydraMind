# CHK-S3-2 — verifier and GateResult contract

- Plan: `PLAN-20260718-002-S3`
- Checkpoint: `CHK-S3-2 verifier-and-gateresult-contract`
- Base / rollback point: `d712e4c594fce9541ea0cd68490fd74d2a7371ae`
- Worktree / branch: `HydraMind-s3-propose-commit` / `codex/plan-20260718-002-s3`
- Scope: WP2 only. GateDecision/apply atomicity and post-admission commit convergence remain WP3.
- Verdict: **ACCEPT_FOR_WP3**. Independent review found no remaining C-04/C-05 blocker after the production-blog runnable-surface contradiction was corrected.

## 1. Architectural outcome

WP2 freezes quality proof and gate authorization without adding another control path:

1. `control/episode_contracts.py`, `control/verifier_contracts.py`, and `control/gate_contracts.py` own the cross-layer wire contracts. Architecture tests reject any dependency from those contracts back into Orchestration.
2. `VerifierResult` carries evaluator/profile identity, task/quality contract ref and digest, typed proof status (`PROVEN`, `FAILED`, `NOT_PROVEN`, `DEGRADED`), artifact/evidence refs, and typed semantic invocation facts. Free-form `detail` is not an authority field.
3. Each workflow node persists a typed `NodeGatePolicy` before execution. The policy is either a versioned required profile or the exact canonical `NO_GATE_REQUIRED` policy; missing or mismatched policy is non-authorizing.
4. `GateRegistry` is constructed from an immutable evaluator tuple and profile identity. There is no runtime `.register()` mutation path. It retains every applicable evaluator result and aggregates with halt-wins ordering.
5. One frozen, proposal-bound `GateResult` is the gate truth. It binds session/node/execution/trace/outcome, the original proposal digest, persisted policy/profile, evaluator results, consumed verifier evidence, verdict, and either the authorized proposal or a typed `SafetyHalt`.
6. `PASS` and canonical policy-backed `NO_GATE_REQUIRED` authorize only the original proposal. `BLOCK`, `REQUIRES_DECISION`, and `NOT_PROVEN` cannot produce terminal success.
7. Missing gate callable, missing evaluator, evaluator exception/skip, unknown evidence reference, contract drift, incomplete coverage, failed/degraded proof, and provenance mismatch all fail closed.

This preserves owner boundaries: Verifier produces evidence, Gate evaluates authorization, Control consumes the immutable result, and only `SessionService` mutates `RuntimeSession`.

## 2. Runtime convergence and old-path removal

- Goal runtime always assembles the required verifier profile and injects one `GateFn` into Control.
- Workflow runtime either loads one declared immutable `GateRegistry` or assembles the same built-in verifier profile. Node policy must match the registry profile.
- Workflow YAML parses `gate_policy` only as a top-level typed field; hiding it inside `config` is rejected.
- Goal planning derives node policy from the admitted `TaskContract`, and reverse validation rejects planner/config drift.
- The CLI doctor tool loop uses the canonical persisted no-gate policy and the same registry path; it does not rely on missing-gate completion.
- Documentation and examples no longer advertise `open_runtime_decision(AgentReport)` or `required_tool_evidence` as active authority surfaces.

`GoalSpec.required_tools` is deliberately **NOT_SUPPORTED** in this checkpoint. Goal admission and CLI/doctor entry points reject a non-empty declaration with `required_tools_unsupported` until a typed required-effect contract exists. The former ledger-derived evidence helper and goal-scenario ledger verifier were removed rather than retained as a dormant bypass.

The production-blog scenario preserves its non-empty `required_tools` as an unmet future contract. It is now a blocked specification: `run_scenario.sh` exits 3 before runtime admission, and its README/architecture/operations docs no longer claim a current end-to-end pass. Deleting the requirement to regain execution would be a bypass and is explicitly prohibited.

## 3. Fail-closed coverage matrix

The focused suites cover:

- exact verifier profile and contract provenance;
- artifact existence, containment, deterministic content, and semantic rubric results;
- provider/model/token/trace provenance for semantic invocations;
- missing, duplicate, foreign, failed, degraded, or contradictory verifier evidence;
- incomplete quality coverage, including `verifier_coverage_mismatch`;
- evaluator exception, `None`, contract mismatch, unknown result/evidence refs, and advisory BLOCK misuse;
- persisted policy missing/mismatch and custom profile mismatch;
- halt-wins aggregation while retaining earlier PASS results;
- canonical `NO_GATE_REQUIRED` success and all forged/no-policy variants;
- immutable result identity and rejection of nested free-form mutation authority;
- goal/runtime/CLI/example production assembly through the same gate path;
- auto repair remaining non-authorizing until a new execution produces new evidence and a new GateResult.

One old worker test previously expected completion even though its quality contract required `quality.min_length` and `quality.required_sections` while the runtime produced only artifact existence/containment evidence. It now correctly expects `WAITING_GATE` plus `verifier_coverage_mismatch`; no fake runner or default PASS was added.

## 4. Verification evidence

Focused WP2 matrix:

```text
99 passed in 1.94s
```

Final full regression, excluding only seven pre-existing baseline failures and the two explicit WP3 RED controls:

```text
952 passed, 9 deselected in 21.90s
```

The seven baseline deselections are the recorded S1 audit snapshot, two existing approved-process CLI cases, three existing P0 acceptance-script cases, and the existing Windows process-run newline case. They were present before S3 and were not repaired or reclassified here.

Static verification:

```text
mypy --strict src/hydramind
Success: no issues found in 150 source files

ruff check src tests examples scripts
All checks passed!

git diff --check
exit 0 (CRLF conversion notices only)
```

Implementation-content manifest (all 99 modified/untracked non-checkpoint files, sorted path + per-file SHA-256, then SHA-256 of the UTF-8 manifest):

```text
cad6f5b4cad834724ebe23f5675a3f7977b16376bfee22b6d98ec8ec2c5b5c46
```

The worktree is intentionally uncommitted. `HEAD` remains the rollback point `d712e4c594fce9541ea0cd68490fd74d2a7371ae`; no commit or stage action was authorized.

## 5. Deferred WP3 RED controls

Both WP3 controls still fail at their intended assertion:

```text
test_s3_red_gate_decision_and_transition_are_one_commit
test_s3_red_duplicate_pause_requires_atomic_post_admission_commit

2 failed in 0.90s
```

- Injected transition failure still leaves a committed GateDecision/node approval.
- Replay after a partial PAUSE still records a second durable Gate.

These are C-06 atomic commit defects, not C-04/C-05 proof-authority defects. WP2 did not introduce a temporary consumption phase, admitted-gate state, retry shim, or partial-commit recovery branch to hide them.

## 6. Scope and stop-rule audit

- No policy DSL, dynamic evaluator loader, compatibility union, report wrapper, string parser, or second state machine was added.
- No S4 child/member durable identity was added; team effect occurrences remain bound by Control-owned `effect_request_id`.
- No S5 outbox, reconciliation, observer convergence, crash compensation, or distributed transaction was added.
- No verifier or gate selects business repair policy. A non-empty PlanDelta cannot rewrite old failed proof into quality PASS.
- Legacy `default_apply_deriver`, `coerce_apply_intent`, dict authorization metadata, direct session completion, and multi-put GateDecision/apply remain visible WP3 deletion/convergence targets. This checkpoint does not claim C-06, C-07, C-09, C-10, or O-04 closure.
- `required_tools` remains unsupported rather than receiving a session-global heuristic, prompt-based check, or scene-specific gate branch.

## 7. Independent review

Final independent verdict: `ACCEPT_FOR_WP3`.

The reviewer independently re-anchored C-04/C-05, runtime policy loading, quality coverage mismatch, missing-gate behavior, CLI/example surfaces, and source searches for bypasses. Two review rounds rejected misleading production-blog claims until the script and all reader-facing documentation consistently described the scenario as blocked. The final review found:

- fail-closed verifier coverage and proposal-bound halt-wins GateResult intact;
- no second state machine, policy DSL, compatibility shim, or required-tools ledger bypass;
- quality coverage mismatch preserved as `NOT_PROVEN`;
- production-blog stopped before runtime while retaining its unmet target contract;
- the two atomic REDs and legacy dict authorization correctly deferred to WP3.

WP3 may now begin, but only to converge GateDecision/authorization/transition into one Control-owned commit path and delete the legacy authorization/coercion routes. S4/S5 work remains out of scope.
