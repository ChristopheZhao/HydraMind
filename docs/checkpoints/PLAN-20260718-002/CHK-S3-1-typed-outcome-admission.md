# CHK-S3-1 — typed outcome admission

- Plan: `PLAN-20260718-002-S3`
- Checkpoint: `CHK-S3-1 typed-outcome-admission`
- Base / rollback point: `d712e4c594fce9541ea0cd68490fd74d2a7371ae`
- Worktree / branch: `HydraMind-s3-propose-commit` / `codex/plan-20260718-002-s3`
- Scope: WP1 only. No `GateResult`, gate-policy redesign, or atomic GateDecision/apply implementation is included.
- Verdict: **ACCEPT_FOR_WP2.** The initial `REVISE` findings were remediated, the temporary PAUSE replay state machine was removed under the owner stop rule, and the second independent review found no remaining WP1 blocker.

## 1. Architectural outcome

WP1 closes the lossy and fail-open admission seam identified by CHK-S3-0:

1. `control/episode_contracts.py` is the canonical shared wire boundary. Both Control and Orchestration depend on it; it imports no Orchestration module.
2. Every `NodeAttempt` now records the selected `harness_id` and explicit `LEASED` / `NO_LEASE` mode before Harness invocation.
3. Orchestration carries the complete `ExecutionEpisodeOutcome` through the heartbeat wrapper and into `ControlPlane.consume_execution_outcome`. The former public `open_runtime_decision(AgentReport)` path no longer exists.
4. Harness exceptions become identity-complete typed failed outcomes with exactly one `FAIL` proposal; they no longer collapse to a bare report or let Orchestration choose retryability/recovery policy.
5. Admission validates one occurrence before writing any admission fact: current attempt, envelope/report identity, Harness, trace, lease, one current-node proposal, verifier consistency, and authoritative effect-request / ToolExecution history.
6. The default and explicit-submit Harnesses populate typed model/tool evidence. Native TEAM execution returns a typed evidence bundle containing every completed member model/tool occurrence; no evidence is reconstructed from trace text or free-form detail and no S4 member identity was added.
7. Actual tool evidence carries the opaque Control-owned `effect_request_id`; admission never treats Harness-reported effect status or digest as authority. Provider call ids and round numbers are not globally unique across team members; the request id is the authoritative occurrence identity.

This is an ownership correction, not a local symptom patch: Harness proposes and emits evidence; Control validates occurrence identity; SessionService remains the only `RuntimeSession` writer.

## 2. Canonical occurrence and idempotency

Load-bearing shared models use `ConfigDict(frozen=True, extra="forbid")`. Because Pydantic freezing is shallow for nested dictionaries, admission does not persist or gate on the caller's object. It performs this sequence synchronously:

1. serialize the caller outcome as strict, key-sorted canonical JSON;
2. rebuild a deep-isolated `ExecutionEpisodeOutcome` snapshot from that JSON;
3. calculate SHA-256 from that snapshot;
4. validate and persist only the snapshot;
5. pass only the snapshot to the post-admission phase.

Occurrence identity is `execution_id`:

- same execution + same digest: `DUPLICATE`, no `put`;
- same execution + different digest: `EpisodeAdmissionConflictError`, no `put`;
- new execution: a distinct occurrence even when content is otherwise identical.

The accepted snapshot and digest survive SQLite restart. Mutating nested caller data after admission cannot change the durable fact. This closes idempotency only at the admission boundary. WP1 adds no second post-admission state machine: replay after a partial legacy gate/apply mutation remains a WP3 atomic-commit debt.

## 3. Fail-closed admission checks

Admission rejects before mutation when any of these conditions is present:

- unknown session/execution, non-current attempt, non-running node/attempt;
- top-level session/node/execution/trace/Harness/lease identity disagrees with the nested report or authoritative attempt;
- zero, multiple, or wrong-node proposals;
- a non-`NONE` failure proposes `COMPLETE`;
- `failure=NONE` carries `report.error`;
- `VERIFICATION_FAILED` lacks at least one failed verifier result, or outer verifier evidence differs from report verifier results;
- `NO_LEASE` carries a token or lease metadata;
- `LEASED` lacks the exact live authoritative token;
- an actual tool evidence item lacks `effect_request_id`;
- effect request session/node/execution/call/name/round/trace disagrees;
- request or linked ToolExecution is not the matching terminal `SUCCEEDED`/`FAILED` state;
- request intent digest differs from the Control-owned linked ToolExecution ledger;
- tool evidence does not exactly cover the execution's Control-owned effect requests.
- model evidence omits the authoritative episode `trace_id` or carries a different trace.

Pure-model episodes with no authoritative effect requests require no synthetic effect ID. `PREPARED`, `DISPATCHED`, `FAILED`, and `UNKNOWN` requests cannot masquerade as successful evidence. A legal history may contain an earlier FAILED request followed by a distinct SUCCEEDED request; exact coverage preserves both facts and replays them from SQLite.

## 4. Durable mutation order after WP1

The live path is now:

1. Control opens the execution and persists execution id, trace, Harness and lease mode.
2. Optional lease and tool-effect lifecycle facts are persisted through their existing Control APIs.
3. Harness returns a complete outcome.
4. SessionService canonicalizes and validates the complete occurrence.
5. On first acceptance, one admission `put` stores `admitted_outcome`, its digest, and the report projection on the already-existing attempt.
6. The temporary legacy gate/apply phase consumes that admitted snapshot.

Rejected and conflicting outcomes perform no `put` and invent no attempt.

### Explicit WP3 debt

Steps 5 and 6 intentionally remain separate commits in WP1. WP3 must merge the first durable accepted outcome, immutable `GateResult`/decision, and authorized transition into one store commit. Until then an accepted outcome may be durable while gate/apply has not completed, and replay after a partial PAUSE can repeat gate evaluation/recording. A fault-injection RED preserves that failure model. This checkpoint does not claim C-10 or atomic GateDecision/apply closure.

## 5. Focused evidence

### Green acceptance suite

Command scope:

- episode-contract architecture invariant;
- `tests/control/test_episode_admission.py`;
- both Harness suites and production effect-reference suite;
- leased owner path and unleased mismatch zero-pollution owner path.

The green run deselects only `test_s3_red_duplicate_pause_requires_atomic_post_admission_commit`, which is executed with the other three deferred RED controls below.

Result after REVISE remediation on 2026-07-21:

```text
........................................................................ [ 93%]
.....                                                                    [100%]
77 passed, 1 deselected in 2.01s
```

The control-owned episode-contract dependency-direction guard was rerun separately: `1 passed in 0.06s`.

Coverage includes canonical ordering/extra rejection, deep snapshot isolation, admission duplicate/conflict, proposal matrix, Harness/lease modes including expiry, exact model trace identity, verifier failure without `report.error`, failed-then-succeeded effect history and SQLite replay, effect status/intent binding, pure model admission, both production Harnesses carrying TEAM member tool evidence even when provider call ids collide, Orchestrator catch-all ownership, durable TEAM resume, and Control's unique API.

### Static verification

```text
mypy --strict src/hydramind
Success: no issues found in 148 source files

ruff check .
All checks passed!

git diff --check
exit 0
```

The main worktree was also checked after the earlier path correction and is clean; all S3 artifacts are confined to the S3 sibling worktree.

### Deferred RED controls

Four deferred tests fail at their intended assertions:

```text
test_s3_red_missing_gate_cannot_implicitly_complete_node
test_s3_red_required_verifier_without_provenance_is_non_authorizing
test_s3_red_gate_decision_and_transition_are_one_commit
test_s3_red_duplicate_pause_requires_atomic_post_admission_commit

4 failed in 0.95s
```

They are not WP1 regressions. They are the acceptance anchors for WP2 gate authorization/provenance and WP3 atomic outcome/decision/apply.

## 6. Scope exclusions and follow-on

- No `GateResult` type or gate-policy behavior was added (WP2).
- No GateDecision / transition atomic commit was added (WP3).
- No `OutcomeConsumptionPhase`, admitted-gate binding, or post-admission recovery branch was added. The legacy gate/apply partial-commit window remains a WP3 deletion/convergence target rather than a second WP1 state machine.
- TEAM evidence intentionally has no durable member/actor identity; S3 binds action occurrences by `effect_request_id`, while S4 owns actor identity.
- If any Harness raises after an authoritative effect request exists but before it can return its typed evidence bundle, admission fails closed because exact effect coverage is absent. Carrying partial evidence across exceptional unwinds is assigned to S5 exceptional-unwind/reconciliation; WP1 does not weaken admission or add a side channel to hide it.
- No full baseline was run, per the WP1 execution contract; focused owner-path, static and diff checks were run.
- Legacy direct-report test callers outside the WP1 owner matrix are not a production compatibility surface. They must be migrated to typed outcome fixtures as their WP2/WP3 semantics are rewritten; no production report wrapper or union overload was retained.

Next admissible step is independent CHK-S3-1 review. Only after acceptance should WP2 introduce the immutable, proposal-bound authorization contract.

## 7. Stop-rule scope audit

- **Episode facts only:** new shared types carry execution/report/model/tool/verifier/proposal/recovery facts needed by episode admission. They do not define `GateResult`, authorization/commit state, or durable child/member identity.
- **No policy migration into Orchestration:** TEAM code only constructs and aggregates typed model/tool evidence. It does not interpret quality, parse trace/detail text, authorize transitions, or select commit policy. The generic Harness catch-all emits `UNKNOWN` plus the required safe `FAIL` proposal and no recovery signal.
- **One Control entry:** production search finds only `ControlPlane.consume_execution_outcome`; the former direct-report entry and public report mutation path are absent. No union overload, proxy property, compatibility shim, or second Control admission route was added.
- **No temporary second state machine:** source/test search finds no `OutcomeConsumptionPhase`, admitted-gate field, admitted-gate service API, or post-admission recovery branch. Duplicate PAUSE after partial apply is deliberately RED for WP3.
- **TEAM occurrence identity remains narrow:** `effect_request_id` binds authoritative action occurrences. Provider call id/round may collide; no S4 actor identity was added to evidence.
- **Known fail-closed debt:** if a Harness unwinds after creating an effect request but before returning its evidence bundle, exact coverage rejects the outcome. WP1 does not add an exception-policy side channel or weaken admission to conceal that condition.

## 8. Independent re-review

- Verdict: `ACCEPT_FOR_WP2`.
- The reviewer independently re-anchored the four initial blockers and confirmed they are closed: Orchestration no longer chooses recovery policy, TEAM evidence is carried through an internal typed bundle, ExplicitSubmit/model evidence is trace-bound, and FAILED→SUCCEEDED effect history survives admission and SQLite replay.
- Source search found no temporary outcome-consumption phase, admitted-gate field/API, recovery branch, direct-report Control entry, compatibility proxy, trace/detail reconstruction, or S4 member identity.
- The four deferred REDs remain assigned to their legitimate owners: missing gate and verifier provenance to WP2; GateDecision atomicity and duplicate PAUSE partial commit to WP3.
- Non-blocking governance note: exceptional unwind after effect persistence remains fail-closed and is owned by S5 reconciliation, not by an expanded S3 contract.
