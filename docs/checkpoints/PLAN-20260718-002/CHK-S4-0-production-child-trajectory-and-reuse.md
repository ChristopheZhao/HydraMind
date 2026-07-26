# CHK-S4-0 — Production child trajectory and reuse decision

- Plan: `PLAN-20260718-002-S4`
- Checkpoint: `CHK-S4-0 production-child-trajectory-and-reuse`
- Contract: `dev-notes/plans/PLAN-20260718-002-S4-contract.md`
- Base / rollback point: `3811be67f5028a964b30911653a04a795d91ae20`
- Worktree: `D:\code\agent\framework\HydraMind-s4-control-owned-mas`
- Branch: `codex/plan-20260718-002-s4`
- Scope: WP0 only. Production code is unchanged. Five focused RED tests were added.

## 1. WP0 architecture verdict

The current child path is a **partial fix**, not a durable native-MAS closure.
Top-level node execution already follows `ExecutionHarness -> ExecutionEpisodeOutcome
-> GateResult -> Control commit`, but SUBAGENT and TEAM children do not recursively
reuse it.

The single remaining root cause is:

> Orchestration instantiates a provider-backed child handle whose model/tool loop
> executes before Control owns the child delegation/attempt/turn/lease, and the
> child's evidence is later folded into the outer node outcome instead of receiving
> its own GateResult-bound Control commit.

This is an ownership defect. It cannot be closed by more logging, a raw recorder,
provider-handle retry logic, or an Orchestration-owned durable map.

## 2. Decision ownership used by this inventory

| Decision / fact | Legitimate owner | Current path / defect |
|---|---|---|
| Whether and why to delegate; role/instructions/tools | Agent/Harness request | Typed `SubagentSpawnRequest` exists but is ephemeral and not bound to Control before spawn. |
| Coordination, routing, topology and spawn timing | Orchestration | `SubagentSpawner` is correctly in Orchestration. Its returned handle incorrectly owns the provider loop. |
| Child model/tool loop and episode outcome/evidence | Existing `ExecutionHarness` | Child execution uses `_ProviderSubagentHandle.send()` and `MemberTurnStrategy`, not `ExecutionHarness.run_episode()`. |
| Delegation/attempt/turn/lease identity before effect | Control | TEAM starts a durable interaction, but creates/completes its turn only after the child model effect; production never grants a turn lease. SUBAGENT has no child durable occurrence. |
| Child transition authorization | GateResult | Only the outer node outcome is gated. A child has no occurrence-bound `ExecutionEpisodeOutcome`/`GateResult`. |
| Authoritative child completion | Control single writer | TEAM writes completed turn, message, protocol outcome and interaction completion through separate `put()` operations. |
| Tool-effect request identity | S2B Control path | Existing `effect_request_id`/`UNKNOWN` path is valid and must be reused unchanged. |

## 3. Production caller graph

### 3.1 Correct outer-node authority chain

`OrchestratorAgent.run_session` performs the correct top-level order:

1. `agent.py:298-308` calls `ControlPlane.open_node_execution`, which persists the
   selected outer Harness and node attempt.
2. Optional node-execution lease is granted at `agent.py:309-318`.
3. `agent.py:320-336` invokes the selected Harness.
4. `agent.py:373-376` submits the complete `ExecutionEpisodeOutcome` to Control.
5. `SessionService.commit_execution_outcome` validates the occurrence, binds the
   `GateResult`, and commits through the S3 authority chain.

S4 must recurse this already-correct shape for children. It must not create a second
top-level `RuntimeSession` or a second orchestration mainline.

### 3.2 SUBAGENT production bypass

Default Harness:

```text
HydraMindExecutionHarness.run_episode
  -> AgentNodeInvoker.invoke
    -> AgentNodeInvoker._dispatch_subagent
      -> AgentExecutionRuntime.invoke_subagent
        -> SubagentSpawner.spawn
          -> _ProviderSubagentHandle
            -> _ProviderSubagentHandle.send
              -> ModelProvider.complete
```

Anchors:

- mode dispatch: `agent_invocation.py:127-131,257-280`;
- delegation request and spawn: `agent_execution.py:117-128`;
- direct child model effect: `agent_execution.py:145-146` and
  `subagent_spawn.py:93-143`;
- the provider-owned loop is explicit at `subagent_spawn.py:122-127`.

The `ExplicitSubmitExecutionHarness` reaches the same bypass for its first
SUBAGENT call at `explicit_submit_execution_harness.py:293-312`. Subsequent submit
rounds call `AgentExecutionRuntime.invoke_model` directly at lines `198-208` and
`256-266`, so the first provider-backed handle is not a child Harness episode.

There is no child delegation/attempt/turn/lease admission, child
`ExecutionEpisodeOutcome`, child verifier/GateResult, or child Control commit in
this graph.

### 3.3 TEAM production bypass

Both Harnesses delegate TEAM coordination to the same `CollaborationExecutor` /
`NativeTeamExecutor`; the selected Harness only swaps `MemberTurnStrategy`.

Current order in `collaboration_team.py`:

1. `94-129`: derive a node-scoped durable interaction ID and persist the TEAM
   interaction.
2. `137-165`: the in-memory kernel scheduler selects the next member; trace and
   preview `turn_started` events are emitted.
3. `166-173`: `NativeTeamMemberRunner.run` spawns the provider-backed handle and
   performs the first child model effect.
4. `179-210`: completed trace/preview events are emitted.
5. `211-228`: Control first records the authoritative turn as `COMPLETED`, then
   records its full message in a second write.
6. `258-273`: protocol outcome is written later, when applicable.
7. `301-306`: the durable interaction is marked completed in another write.

`NativeTeamMemberRunner.run` calls `subagent.send()` before any Control turn
admission (`collaboration_member.py:57-88`). Every later member model round also
calls the same handle at `collaboration_member_strategy.py:107-177`.

The turn-lease implementation already exists under
`interaction_turn_lease.py:122-251`, but repository-wide call search shows
`grant_turn_lease()` is invoked only by Control unit tests and one recovery test;
no production Orchestration caller grants it before a member effect.

The child model/tool evidence is collected into `CollaborationInvocationResult`
and then folded into the outer TEAM node outcome. The child itself never forms an
occurrence-bound outcome/GateResult/commit.

## 4. Confirmed failure windows

### F1 — Provider-handle execution bypass

`_ProviderSubagentHandle.send()` directly invokes `ModelProvider.complete()`.
Deleting or making this path unreachable is required; moving its fields into a
new provider-handle state machine would preserve the defect.

### F2 — Side effect before child Control claim

TEAM persists the interaction before the child call, but has no durable turn,
attempt identity or lease until after the provider returns. SUBAGENT has not even
created an interaction/turn occurrence. A crash during the call therefore leaves
no authoritative child claim that can be resumed or rejected as stale.

### F3 — Same identity, different request silently accepted

`start_durable_interaction` returns any existing interaction with the same ID
without comparing execution/team/protocol/member/workspace bindings
(`session_durable_interactions.py:60-68`). `record_durable_turn` and
`record_durable_message` similarly treat matching indexes/IDs as idempotent
without comparing actor/content (`99-140`, `143-181`).

The same coordination identity can therefore be replayed with different
semantics and receive the old fact instead of failing closed.

### F4 — Split authoritative completion

The production TEAM path persists a `COMPLETED` turn before its authoritative
message, child outcome/GateResult and interaction completion. Each operation
loads and writes the session separately. A message-store failure leaves a
completed turn with no authoritative child result.

This is a single-Control-store atomicity defect. S4 must close it without an
outbox or projection pipeline.

### F5 — Cancelled session accepts late child success

`SessionService.cancel_session` only transitions the session and clears node
execution leases (`session_lifecycle.py:67-82`). It does not revoke/close durable
turn claims or make interaction writes fail closed. A child whose provider call
returns after cancellation can still record a completed turn/message and mark the
interaction `COMPLETED`.

S4 only blocks new child admission and late success commit. It does not add
provider cancellation, remote kill, compensation or exactly-once guarantees.

## 5. Reuse matrix

| Required S4 fact / behavior | Existing primitive | Reuse decision | Minimal bounded gap |
|---|---|---|---|
| Typed delegation request | `SubagentSpawnRequest`, `AgentSpec`, `TeamSpec` | Reuse request/config types; no DSL. | Persist a canonical request snapshot/digest and parent binding before spawn. |
| Durable coordination envelope | `RuntimeSession.durable_interactions`, `DurableInteraction` | Reuse the existing Control-owned aggregate and store. | It is TEAM-shaped and cannot losslessly represent SUBAGENT. Generalize this envelope minimally; do not invent a fake `TeamSpec` or parallel aggregate. |
| Child occurrence / attempt | top-level `NodeAttempt`; `DurableTurn` | Do not create a child `RuntimeSession` or synthetic workflow node. Reuse `DurableTurn` as the child occurrence carrier inside the existing interaction envelope. | `DurableTurn` lacks immutable child attempt ID, parent execution/request/Harness binding and outcome/GateResult binding. Add only fields proven by the RED trajectories. |
| Child turn + lease | `DurableTurn`; `grant/heartbeat/release/recover_turn_lease` | Reuse the existing turn and lease implementation. | Wire admission before spawn; add conflict checks and cancel/late-result rejection. Do not add a second lease subsystem. |
| Child execution | `ExecutionHarness.run_episode`, both existing Harnesses | Reuse exactly this replaceable seam recursively. | Replace the provider-backed handle execution with a child episode request; Orchestration still owns the spawn act/timing. |
| Child outcome/evidence | `ExecutionEpisodeOutcome` and current verifier evidence | Reuse the S3 typed outcome. | Bind a child outcome to its durable turn occurrence rather than only folding evidence into the outer TEAM result. |
| Child authorization/commit | `GateResult`, episode admission, `SessionService` commit pattern | Reuse GateResult evaluation and the Control single-writer commit semantics. | Admission currently locates only a top-level `NodeAttempt`; extend the shared occurrence validation/commit path to the durable child turn without a caller-filled PASS or separate raw recorder. |
| Tool side effects | S2B `EffectRequest`, `effect_request_id`, `UNKNOWN` | Reuse unchanged. | Child tool evidence must bind to the child occurrence while retaining the existing effect ledger. No child `UNKNOWN`. |
| Restart | interaction lookup, completed turns, turn-lease recovery | Reuse. | Resume only committed child occurrences; expired/uncommitted work remains non-completed. |
| Cancel | `SessionStatus.CANCELLED`, lease clearing | Reuse terminal session truth. | Make child admission/commit check terminal state and revoke/close relevant turn claim; no provider cancellation contract. |

### WP0 bounded type-growth decision

The RED trajectories prove that existing field shapes are insufficient, but they
do **not** justify a new aggregate family or scheduler.

WP1 may make only this bounded contract change:

1. minimally generalize the existing `DurableInteraction` envelope so SUBAGENT
   and TEAM can share one Control-owned delegation/interaction truth without
   fabricating team semantics;
2. minimally extend/reuse `DurableTurn` as the child occurrence/attempt carrier,
   with immutable delegation/parent/Harness binding plus the existing lease;
3. reuse `ExecutionEpisodeOutcome`, `GateResult` and the S3 Control commit rules
   for that occurrence;
4. provide one Control admission operation that persists the required facts
   before Orchestration spawns, and one Control commit operation that cannot split
   the child outcome/authorization/turn completion/message;
5. delete the provider-backed handle loop and route the child through the selected
   existing Harness.

Names and storage helpers remain implementation details, but any proposal that
adds `DurableDelegation` beside `DurableInteraction`, a child `RuntimeSession`, a
provider-handle FSM, an Orchestration ledger, or a scheduler is rejected.

## 6. Focused RED evidence

Persistent RED tests:

- `tests/orchestration/test_s4_owner_boundary_red.py::test_s4_red_spawn_act_does_not_own_a_provider_execution_loop`
- `tests/orchestration/test_s4_owner_boundary_red.py::test_s4_red_team_child_has_control_claim_before_provider_effect`
- `tests/orchestration/test_s4_owner_boundary_red.py::test_s4_red_conflicting_interaction_identity_is_zero_pollution`
- `tests/orchestration/test_s4_owner_boundary_red.py::test_s4_red_completed_turn_cannot_split_from_authoritative_message`
- `tests/orchestration/test_s4_owner_boundary_red.py::test_s4_red_cancel_rejects_late_child_success`

Command, with the current worktree forced ahead of the S3 virtual environment's
editable install:

```powershell
$env:PYTHONPATH = 'D:\code\agent\framework\HydraMind-s4-control-owned-mas\src'
D:\code\agent\framework\HydraMind-s3-propose-commit\.venv\Scripts\python.exe `
  -m pytest -q tests/orchestration/test_s4_owner_boundary_red.py
```

Result: exit `1`, expected for WP0; **5 failed in 1.68s**.

Failure mapping:

1. `_ProviderSubagentHandle` still exists and owns a `.complete()` call.
2. The first TEAM provider effect observes an interaction with no turn.
3. Conflicting interaction identity does not raise.
4. Injected message-write failure leaves a completed turn without its message.
5. Cancellation during the provider call is followed by interaction/turn completion.

The test file itself passes Ruff:

```text
All checks passed!
```

## 7. Agentic MAS review

1. **Verdict:** the target is a root-cause fix; the current implementation is
   partial and contains a production bypass.
2. **Boundary findings:** Orchestration correctly owns spawn, but the returned
   provider handle steals Harness execution; Control records child truth too late;
   the outer GateResult cannot authorize an unrepresented child occurrence.
3. **Risk:** restart, conflicting redelivery or cancellation can accept a stale or
   semantically different child result, while tests still report a completed TEAM.
4. **Minimal repair:** reuse/generalize the existing interaction/turn/lease
   aggregate, recursively invoke an existing Harness, then reuse GateResult and
   Control commit. Do not add policy or scheduling decisions.
5. **Tests:** preserve the five RED trajectories, then add focused child
   outcome/Gate binding and two-Harness conformance assertions during WP1/WP2.

## 8. CHK-S4-0 entry/stop decision

This inventory is ready for `checkpoint-gatekeeper` consumption. It does not
itself emit a gate verdict.

WP1 must not begin if its proposed first change is any of:

- a new delegation aggregate family, child session, provider-handle state machine
  or scheduler;
- Orchestration-owned durable state or Control-owned actor/strategy selection;
- a raw/posthoc recorder around the existing provider loop;
- per-model-call or per-tool-call MAS claims;
- queue/outbox, observer/memory convergence, live provider, provider expansion or
  external exactly-once;
- preserving the old path via a compatibility shim.
