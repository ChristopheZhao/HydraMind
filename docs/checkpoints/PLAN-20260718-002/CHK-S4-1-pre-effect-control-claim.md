# CHK-S4-1 — Pre-effect Control claim

- Plan: `PLAN-20260718-002-S4`
- Checkpoint: `CHK-S4-1 pre-effect-control-claim`
- Contract: `dev-notes/plans/PLAN-20260718-002-S4-contract.md`
- Base / rollback point: `3811be67f5028a964b30911653a04a795d91ae20`
- Worktree: `D:\code\agent\framework\HydraMind-s4-control-owned-mas`
- Branch: `codex/plan-20260718-002-s4`
- Scope: WP1 only.

## Result

SUBAGENT and TEAM now call one Control-owned admission operation before
Orchestration invokes `SubagentSpawner.spawn()` or any child model/tool side
effect. That operation uses the existing parent session aggregate and completes
one store write containing:

- the durable interaction/delegation envelope;
- the child turn occurrence and stable attempt identity;
- parent execution, actor, selected Harness and canonical request digest;
- the active turn lease and owner.

No child `RuntimeSession`, delegation aggregate family, provider state machine,
Orchestration ledger, scheduler, queue/outbox, or S5 convergence facility was
added.

## Minimal contract changes

- `DurableInteraction` now distinguishes `subagent` from `team`; its TEAM-only
  fields are optional instead of fabricating team semantics for SUBAGENT.
- `DurableTurn` carries only the missing immutable occurrence bindings:
  `attempt_id`, `parent_execution_id`, `harness_id`, and `request_digest`.
- `SessionService.admit_child_execution` is the single writer. It hashes the
  typed request payload, validates terminal session state and immutable identity,
  composes the existing interaction and turn-lease helpers, then performs one
  store write.
- Exact redelivery with a live claim is a no-op without a session-version bump.
  Same identity with a different parent, actor, Harness, or request fails before
  mutation.
- Existing lease-expiry recovery remains explicit. A new outer execution may
  reclaim the same child occurrence only after Control has marked that turn as
  recovered; it cannot silently replace the original parent/attempt binding.

## Production ordering

### SUBAGENT

```text
typed SubagentSpawnRequest
  -> Control.admit_child_execution
     -> interaction + turn/attempt + lease, one SessionStore.put
  -> SubagentSpawner.spawn
  -> child model/tool side effect
```

### TEAM

```text
scheduler selects member
  -> typed SubagentSpawnRequest
  -> Control.admit_child_execution
     -> interaction + member turn/attempt + lease, one SessionStore.put
  -> SubagentSpawner.spawn
  -> member model/tool side effect
```

Orchestration still chooses routing and spawn timing. Control validates and
records caller-supplied agent decisions; it does not select actor, topology,
Harness, retry strategy, or Gate verdict.

## Failure and idempotency evidence

- First admission persists every required fact before the provider callback.
- Same identity and same canonical request returns the stored fact without a
  second write.
- Different parent execution, actor, selected Harness, or typed request digest
  raises `DurableInteractionConflictError` with a byte-for-byte unchanged
  `RuntimeSession`.
- Injected admission `SessionStore.put` failure leaves no durable interaction.
- A terminal session rejects new child admission before spawn/effect.
- Existing TEAM resume now observes the interrupted member as a PENDING leased
  turn; only explicit expired-lease recovery allows another worker to claim it.

## Agentic MAS review

1. **Verdict:** root-cause fix for WP1; S4 as a whole remains partial.
2. **Boundary findings:** Harness-originated typed request data is preserved;
   Orchestration only sequences admission then spawn; Control owns validation and
   persistence. No lower layer selects agent strategy or Gate outcome.
3. **Risk remaining:** the provider-backed child handle, split
   turn/message/outcome commit, and late success after cancellation remain
   executable.
4. **Minimal next repair:** WP2 must replace the provider-owned child loop with
   the existing `ExecutionHarness` and bind its outcome/evidence to a child
   `GateResult`; it must not add another runtime or recorder.
5. **Tests:** the three remaining RED trajectories stay failing and are excluded
   from the WP1 pass set by exact node ID, not weakened assertions.

## Validation

- Focused WP1 admission/production matrix:
  `11 passed, 3 deselected in 0.76s`.
- Durable interaction, lease, collaboration, resume and Harness matrix:
  `65 passed`; the only three failures were the exact deferred WP2/WP3 RED
  node IDs.
- Comparable full regression:
  `973 passed, 10 deselected in 20.99s`.
  - seven deselections are the accepted S3 environment baseline;
  - three are the exact provider-loop, split-commit, and cancel/late-result RED
    trajectories reserved for WP2/WP3.
- Ruff: `All checks passed!`.
- mypy strict: `Success: no issues found in 149 source files`.
- `git diff --check`: exit 0; only LF-to-CRLF working-copy warnings.
- Exact accepted base remains `HEAD` and is an ancestor of the worktree.

## Deferred RED — not waived

- `test_s4_red_spawn_act_does_not_own_a_provider_execution_loop`
- `test_s4_red_completed_turn_cannot_split_from_authoritative_message`
- `test_s4_red_cancel_rejects_late_child_success`

These are checkpoint boundaries, not accepted defects. They remain mandatory
GREEN signals for WP2/WP3 and final S4 acceptance.
