# CHK-S2B-0 — Effect entry and failure inventory

## Production caller graph

1. Model providers emit vendor-neutral `ToolCall` values from
   `hydramind.harness.base`.
2. `AgentToolLoop` in `hydramind.orchestration.agent_tools` authorizes each call,
   asks `ToolRegistry` for effect metadata, writes the Control ledger, dispatches
   the registered handler, writes the result, and emits redacted trace evidence.
3. The ordinary execution harness, explicit-submit harness, and collaboration
   member strategies all converge on `AgentToolLoop.execute_tool_round`.
4. `ControlPlane` delegates all durable mutations to `SessionService`.
5. `RuntimeSession` is serialized losslessly by both `InMemorySessionStore` and
   `SqliteSessionStore`; node executions own the projected `ToolExecution` ledger.
6. `SessionService.recover_expired_node_executions` delegates lease detection to
   `session_node_lifecycle`, persists the recovered session, then emits recovery
   observations.

## Old correctness paths to delete

- `AgentToolLoop.successful_results_by_fingerprint` automatically merges distinct
  calls inside one process.
- `ToolRegistry._tool_effect_fingerprint` hashes a redacted payload and therefore
  collides for distinct URLs and secret-shaped arguments.
- `SessionService.lookup_tool_effect_result` and
  `SessionService.record_tool_effect_result` use
  `processed_idempotency_keys[kind=tool_effect]` as a cross-delivery success cache.
- The queue crash test treats a newly emitted, identical `ToolCall` as redelivery
  without an explicit durable request identity.

## Failure windows to preserve as facts

- A failure while persisting PREPARED or DISPATCHED must occur before the adapter
  handler and therefore yields zero handler calls.
- A process loss after DISPATCHED but before durable completion leaves no evidence
  that can prove success or failure. Expired node-execution recovery must persist
  UNKNOWN and must not dispatch or reconcile the effect.
- A durable completion failure after the handler returns leaves the request
  DISPATCHED; a ToolExecution preview cannot upgrade it to success.

## Ownership decisions

- Agent/model output decides that a new tool call is wanted, but cannot allocate
  or derive a request identity.
- Only Control allocates a new opaque request id and writes request state.
- Explicit redelivery supplies an already-existing request id; an unknown,
  cross-session, or caller-invented id is rejected and never creates a request.
- ToolRegistry defines effect scope and executes an authorized request. It has no
  durable identity, dedupe, or recovery authority.
- Intent digest is computed from strict raw JSON before redaction but only the
  digest and redacted projection are persisted.
