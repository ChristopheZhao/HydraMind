# CHK-S4-2 — Recursive child Harness and Gate

- Plan: `PLAN-20260718-002-S4`
- Checkpoint: `CHK-S4-2 recursive-child-harness-and-gate`
- Contract: `dev-notes/plans/PLAN-20260718-002-S4-contract.md`
- Base / rollback point: `3811be67f5028a964b30911653a04a795d91ae20`
- Worktree: `D:\code\agent\framework\HydraMind-s4-control-owned-mas`
- Branch: `codex/plan-20260718-002-s4`
- Scope: WP2 only.

## Result

WP2 is a root-cause owner-boundary repair, not a symptom patch.

SUBAGENT and TEAM member execution now share this production trajectory:

```text
Agent/Team typed delegation request
  -> Control admits parent-bound child turn/attempt/lease
  -> Orchestration performs spawn timing
  -> selected ExecutionHarness.run_episode(child request)
  -> complete child ExecutionEpisodeOutcome + evidence
  -> Control evaluates child-bound GateResult
  -> one Control commit for outcome + GateResult + message + turn + lease release
```

No child `RuntimeSession`, provider handle state machine, member-owned tool loop,
Orchestration ledger or raw recorder authority was introduced.

## Minimal implementation

- `ExecutionEpisodeRequest` carries the typed delegation request only when the
  selected Harness recursively runs a child.
- `HydraMindExecutionHarness` and `ExplicitSubmitExecutionHarness` both execute
  child delegations with their existing model/tool-loop semantics and produce
  the existing typed outcome/evidence contract.
- `SubagentSpawner` no longer constructs a provider-backed execution handle. It
  capability-checks and returns only the already-admitted ephemeral child
  identity/request; it performs no model/tool call and owns no durable state.
- `NativeTeamMemberRunner` delegates to the shared
  `AgentExecutionRuntime.invoke_child_episode` seam. The separate
  `collaboration_member_strategy.py` provider/tool-loop state machine is
  deleted.
- Child admission verifies that the parent attempt really exists, belongs to
  the node, is the latest RUNNING attempt, and selected the same Harness.
- Child tool calls retain the child attempt as their execution identity while
  reusing the parent node attempt's existing S2B effect ledger.

## Gate and completion authority

Each `DurableTurn` persists the canonical built-in child policy. That policy
proves child execution integrity and explicit no-task-gate status; it does not
copy the outer task's quality gate onto every partial TEAM contribution.

The outer workflow node remains the sole task-verification boundary. It
aggregates child results, runs the configured task verifier, and consumes the
workflow node's persisted gate policy. This keeps a partial TEAM member from
being falsely judged as the complete task while preserving the existing
`ExecutionHarness → GateResult → Control commit` chain at both levels.

Control evaluates the child policy through an immutable evaluation view, then
validates the resulting `GateResult` against the exact child session, node,
attempt, trace, outcome digest and persisted child policy. Orchestration never
creates a completion label or authorization.

On an authorizing result, one `SessionStore.put` records:

- the full immutable child outcome and digest;
- the immutable `GateResult`;
- the authoritative child message;
- the terminal turn status and completion time;
- removal of the child turn lease.

Store failure leaves the pre-existing PENDING claim unchanged. Wrong Harness,
wrong trace, cross-child outcome, stale/expired lease, terminal session and
conflicting duplicate outcomes fail before completion mutation.

## Evidence ownership

Child model/tool evidence remains on each authoritative `DurableTurn`. The
outer TEAM outcome no longer duplicates those occurrences under the parent
trace. The parent node attempt still owns the single effect ledger, while each
`ToolExecution` and `EffectRequest` records the child attempt id that actually
performed the effect.

This avoids both evidence loss and a second durable child effect ledger.

## Old-path deletion

- `_ProviderSubagentHandle`: absent.
- `SubagentHandle`: absent from the execution contract.
- `SubagentSpawner`: contains no `ModelProvider.complete()` call.
- `collaboration_member_strategy.py`: deleted.
- `test_member_turn_strategy.py`: deleted.
- TEAM member production runner: contains `invoke_child_episode`, no private
  `.complete()` call.
- Old handle tests were migrated to assert that spawn preserves the admitted
  request and causes zero provider transport/SDK calls.

## Agentic MAS review

1. **Verdict:** root-cause fix for WP2; S4 as a whole remains partial until WP3.
2. **Boundary findings:** Agent/Team config supplies delegation semantics;
   Orchestration owns routing and spawn timing; Harness owns child episode
   execution; Gate evaluates explicit evidence; Control owns durable claims and
   commits. No layer steals actor, topology, task strategy or quality decisions.
3. **Risk remaining:** an expired uncommitted child claim cannot yet be safely
   resumed under a fresh parent execution because its original trace/parent
   binding is immutable. Cancel already rejects new admission and late first
   completion, but WP3 must close outstanding claims and prove bounded restart.
4. **Minimal next repair:** use existing recovery marker/turn lease facts to
   reissue an execution claim without rewriting committed child identity;
   atomically close pending claims on cancel. Do not add child `UNKNOWN`,
   provider cancellation, retry scheduler, queue/outbox or reconciliation.
5. **Tests:** parent/actor/Harness/request conflicts, pre-effect provider
   callback snapshots, both-Harness child evidence, wrong-Harness outcome,
   atomic store failure, child effect ledger identity, provider-loop AST guards
   and exact WP3 resume RED.

## Validation

- Core WP2 owner path: `45 passed in 1.45s`.
- Broader Control/Harness/architecture/SQLite matrix:
  `297 passed in 6.04s`.
- Migrated spawn/event/member contracts: `44 passed in 0.78s`.
- Comparable full regression: `976 passed, 8 deselected in 28.76s`.
  - seven deselections are the accepted S3 baseline;
  - one is the exact WP3 expired-claim resume trajectory.
- Ruff final: `All checks passed!`.
- mypy strict final: `Success: no issues found in 148 source files`.
- Base ancestry and diff-check: pass.

## Scope audit

- No queue, outbox, delivery, projection convergence or distributed
  transaction.
- No memory/observer convergence or trace-as-authority path.
- No live provider claim, provider expansion or cross-provider child runtime.
- No new topology, concurrent scheduler, priority, balancing or arbitration.
- No provider cancellation, external exactly-once, child `UNKNOWN`,
  reconciliation or compensation.
- No compatibility shim or second durable Source of Truth.

## Deferred WP3 RED — not waived

`tests/orchestration/test_interaction_resume.py::test_team_resumes_from_durable_state_without_replaying_node`

The test currently fails on the exact immutable trace binding when a recovered
PENDING turn is claimed by a fresh parent execution. This is the intended
`CHK-S4-3` entry condition, not an accepted defect and not a reason to weaken
identity validation.
