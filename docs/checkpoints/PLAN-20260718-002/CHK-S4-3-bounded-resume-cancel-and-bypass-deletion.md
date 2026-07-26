# CHK-S4-3 — Bounded resume, cancel, and bypass deletion

- Plan: `PLAN-20260718-002-S4`
- Checkpoint: `CHK-S4-3 bounded-resume-cancel-and-bypass-deletion`
- Contract: `dev-notes/plans/PLAN-20260718-002-S4-contract.md`
- Base / rollback point: `3811be67f5028a964b30911653a04a795d91ae20`
- Worktree: `D:\code\agent\framework\HydraMind-s4-control-owned-mas`
- Branch: `codex/plan-20260718-002-s4`
- Scope: WP3 only.

## Result

WP3 closes the remaining S4 implementation failure window without adding a
retry framework or a second child lifecycle.

The prior failure was precise: after an expired child turn lease and parent
execution recovery, the fresh parent correctly attempted to continue the
PENDING logical turn, but admission compared the fresh child trace against the
expired occurrence's trace and failed before the child Harness could run.

The repaired trajectory is:

```text
Control recovers expired child lease
  -> durable interaction records exact resume turn index
  -> fresh parent becomes latest RUNNING execution on the same node/Harness
  -> child admission verifies the old turn is PENDING, lease-free and outcome-free
  -> actor + selected Harness + canonical request digest must still match
  -> only attempt/parent/trace are rebound to the fresh occurrence
  -> Control persists the fresh turn lease
  -> Orchestration may spawn
  -> child uses the existing Harness/GateResult/Control commit path
```

Completed turns remain untouched and are reconstructed from their authoritative
messages. The resume test proves the already committed first member is not
replayed, while the recovered second and subsequent members execute once.

## Recovery identity boundary

Rebinding is available only when all of these Control facts hold:

- `recovered_from_turn_index` equals the exact requested turn;
- the existing turn is `PENDING`;
- token, owner and expiry metadata have already been cleared by recovery;
- no child outcome digest or outcome has been admitted;
- no child `GateResult` has been committed;
- no completion timestamp exists.

Before any mutation, admission compares the recovered actor id, selected
Harness and canonical request digest. A changed instruction produces a changed
digest, fails closed before provider/tool side effect, and leaves the recovered
turn byte-for-byte unchanged.

The new parent still passes the existing admission checks: it must exist, belong
to the same node, be the latest RUNNING attempt, keep the node RUNNING and use
the same selected Harness. Control does not choose a worker, actor, topology,
retry count or repair strategy.

## Cancel closure

`SessionService.cancel_session` already persisted session status and parent
execution lease cleanup through one store put. The same terminal mutation now
also clears outstanding durable child-turn lease token, owner, heartbeat and
expiry fields.

The logical turn stays `PENDING`; cancellation does not invent a child
`CANCELLED`/`UNKNOWN` state or infer an outcome. If an in-flight provider call
returns afterward, child outcome admission reads authoritative session status
and rejects the late success. The cancelled session and cleared child claim
survive a fresh SQLite store instance.

No provider cancellation API, remote kill, compensation or external
exactly-once claim is added.

## Agentic MAS review

1. **Verdict:** root-cause fix for WP3; S4 implementation WPs are closed, while
   final independent acceptance remains `CHK-S4-A`.
2. **Decision ownership:** Agent/Team still supplies delegation semantics;
   Orchestration still owns coordination and spawn timing; Harness still owns
   episode execution; Gate still evaluates evidence; Control alone validates,
   persists, rebinds and revokes durable claims.
3. **No policy theft:** Control does not select an actor, topology, retry policy
   or business repair. Recovery only validates an Orchestration-requested
   occurrence against previously persisted Control facts.
4. **No Gate bypass:** recovered children still execute through the selected
   Harness and require the same child-bound `GateResult` before Control commit.
5. **No symptom patch:** the old trace is not ignored globally. It may change
   only on an outcome-free recovered occurrence; normal idempotent replay and
   all changed logical payloads remain strict conflicts.

## Validation

- Planned RED: three failures at old trace binding / outstanding cancel lease.
- Immediate GREEN: `3 passed in 0.85s`.
- Focused WP3 matrix: `31 passed in 1.07s`.
- Contract production/Harness/Control/SQLite/architecture matrix:
  `237 passed in 7.25s`.
- Comparable full regression:
  `978 passed, 7 deselected in 27.53s`.
  The seven deselections exactly match the accepted S3 Windows/environment
  baseline; the former WP3 resume deselection now passes.
- Ruff: `All checks passed!`.
- mypy strict: `Success: no issues found in 148 source files`.
- Base ancestry and diff-check: pass.

## Scope audit

- No queue, outbox, delivery or projection convergence.
- No memory/observer convergence or raw-recorder recovery authority.
- No live-provider claim, provider expansion or cross-provider runtime.
- No scheduler, retry policy, new topology, priority, balancing or arbitration.
- No provider cancellation, child `UNKNOWN`, reconciliation or compensation.
- No new aggregate, state enum, child session or second durable Source of Truth.

CHK-S4-3 closes WP3 only. Final S4 acceptance, accepted-head creation and
project-memory milestone remain separate governed steps.
