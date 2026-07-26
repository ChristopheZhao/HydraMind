# CHK-S4-3R Review — Child lease and committed-outcome recovery

## Verdict

`PASS` for S4 semantics. The implementation head remains uncommitted, so final
accepted-head provenance is still pending and is not waived by this checkpoint.

## Closed failures

### 1. Long child episode lease

The child admission TTL and heartbeat interval are owned by
`AgentExecutionRuntime`. One heartbeat task refreshes the same Control turn
claim while the selected Harness runs. If heartbeat fails, the local child task
is cancelled and no outcome is committed. No scheduler or provider callback was
added.

### 2. Child effect crash recovery

`SessionService.recover_expired_turn_leases()` now derives recovered child
execution ids, invokes the existing S2B UNKNOWN bookkeeping, then persists the
turn recovery and effect/tool UNKNOWN facts with one store put.
`mark_dispatched_requests_unknown()` uses the existing child-aware effect owner
lookup.

### 3. Post-child-commit / pre-outer-commit crash

Control validates the stored completed turn before allowing reuse:

- same interaction/team binding and canonical child request;
- same actor and selected Harness;
- stored outcome and canonical digest agree;
- GateResult authorizes the stored COMPLETE proposal;
- authoritative message matches the stored outcome;
- old parent is ABORTED when the current parent differs;
- current parent admission is the latest RUNNING attempt.

Control returns the existing interaction without rebinding the committed turn
or writing the store. Orchestration sees the completed turn before spawn and
returns its persisted outcome. SUBAGENT and TEAM tests prove provider call
counts do not increase.

### 4. Dormant raw authority

The public `record_interaction_turn`, `record_interaction_message`,
`record_interaction_outcome`, `complete_interaction` and
`release_turn_lease` success paths were removed from Control, SessionService
and the Orchestration durable protocol. The remaining TEAM success entry
atomically completes only after every scheduled turn is contiguous, belongs to
a declared member and has complete child outcome/Gate/message authority. It is
also bound to the current RUNNING outer execution and rejects terminal
sessions.

## Owner-boundary review

- Harness still produces episode outcome and evidence.
- Orchestration still owns coordination, routing, spawn timing and typed
  protocol aggregation only.
- GateResult remains the sole child completion authorization.
- Control remains the only `RuntimeSession` writer and does not select actor,
  topology or retry policy.
- No provider-handle FSM, raw recorder fallback, Orchestration durable ledger,
  child session, queue/outbox, reconciliation or S5 scope appears.

Independent reviewer verdict: `PASS`, including the final C14
current-parent/cancel binding.
