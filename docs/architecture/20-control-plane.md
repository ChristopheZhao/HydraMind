# 20 — Control Plane

> The single owner of runtime state mutations. Read this with `00-overview.md` §2.

## 1. Position in the Stack

```
Orchestration ─── decides what to do next
       │
       ▼
Control ──────── single writer of RuntimeSession (SoT)
       │
       ▼
Gating ────────── authorizes transitions via GateResult
       │
       ▼
Harness ──────── executes LLM/tool calls
```

The control plane is the **single writer** of runtime state. Orchestrator agents decide and report; the control plane validates and applies. No other layer mutates `RuntimeSession`.

## 2. Data Model

Three nested aggregates carry runtime state:

```
RuntimeSession            (session-level SoT)
├── NodeState[*]          (per workflow node)
│   ├── NodeExecution[*]  (control-owned execution records; `attempt_no` is retry metadata)
│   │   └── ToolExecution[*] (durable redacted tool-call ledger for this execution)
│   │   ├── GateResult     (immutable proposal-bound authorization fact)
│   │   └── TransitionAuthorization[*] (binding used by the committed transition)
│   └── Gate[*]           (durable safety halts and optional external decision)
└── SessionTransitionCommit (typed terminal proposal + GateResult + authorization)
```

This mirrors the reference project's proven schema, with the video-specific
parts removed:

| Reference project | HydraMind P0 | Why |
|---|---|---|
| SQLAlchemy ORM, multi-table joins | Pydantic models + pluggable `SessionStore` | Avoid framework lock-in; SQL persistence is P1 |
| Lease tokens on node execution records | Control-owned execution lease primitives | Lease facts live with `NodeExecution`; distributed CAS/worker enforcement remains later |
| Hard-coded `DEFAULT_NODE_BLUEPRINT` | External `WorkflowBlueprint` config | Removes the largest video-specific debt |

### Status Enums

```python
class SessionStatus(StrEnum):
    QUEUED        # accepted, not yet running
    RUNNING       # at least one node active
    WAITING_GATE  # paused on gate decision
    RESUMING      # gate cleared, restarting
    COMPLETED
    FAILED
    CANCELLED


class NodeStatus(StrEnum):
    QUEUED
    RUNNING
    PENDING_GATE   # awaiting GateResult
    APPROVED       # gate decision = approve
    NEEDS_REVISION # gate decision = revise → back to QUEUED on retry
    COMPLETED
    FAILED
    STALE          # upstream revised, this node's output is invalid


class AttemptStatus(StrEnum):
    RUNNING
    SUCCEEDED
    FAILED
    ABORTED


class ToolExecutionStatus(StrEnum):
    STARTED
    SUCCEEDED
    FAILED
```

Valid transitions are enforced by `states.is_valid_transition(from_, to_)`. The transition matrix is the single source of truth; service methods consult it before any write.

## 3. SessionService

`SessionService` is the only public API for mutating `RuntimeSession`. Categories:

| Category | Methods | Notes |
|---|---|---|
| Lifecycle | `create_session`, `mark_session_running`, `mark_session_waiting_gate`, `mark_session_resuming`, `cancel_session` | Terminal success enters only through `commit_session_transition`; terminal execution failure enters through `commit_execution_outcome` |
| Node episode | `start_node`, `start_node_execution`, `validate_execution_outcome`, `commit_execution_outcome` | The commit writes admitted outcome, `GateResult`, authorization, attempt/node/session transition in one versioned put |
| Workflow revision | `apply_workflow_revision` | Applies dynamic graph changes, preserves history, marks removed nodes `STALE`, and requeues changed/downstream nodes |
| Session transition | `validate_session_transition`, `commit_session_transition` | Validates the Orchestrator-owned proposal against the exact workflow and every committed node authorization, then commits once |
| External gate decision | `commit_gate_decision` | Binds one stable decision identity to one halted `GateResult` and executes that result's original proposal in one put |
| Effect/tool ledger | `prepare_effect_request`, `mark_effect_request_dispatched`, `complete_effect_request` | Durable redacted side-effect identity and result facts under the active execution |
| Execution recovery | `recover_expired_node_executions` | Aborts expired leased `RUNNING` executions and requeues their nodes before worker redelivery scheduling |
| Execution lease | `grant_execution_lease`, `assert_execution_lease`, `heartbeat_execution_lease`, `release_execution_lease` | Durable control-owned lease metadata for worker/runtime hosts; queue transports do not own lease authority |
| Query | `get_session`, `get_node`, `get_latest_gate` | Read-only, returns deep-copied models |

**Concurrency model (P0)**: single-writer per session. Node executions can now
carry lease owner/token/heartbeat/expiry metadata, and the queue worker path
validates agent reports against the active execution lease. `SessionStore`
writes are versioned and reject stale `RuntimeSession` payloads with
`SessionStoreConflictError`; distributed worker safety still needs worker-process
liveness plus production transport visibility/DLQ policy.
Expired leased reports fail closed instead of being accepted as unleased
reports. On redelivery, the orchestrator asks control to recover expired
`RUNNING` node executions before scheduling, so the old execution is retained as
`ABORTED` history and the node becomes `QUEUED` for a fresh execution.

**Persistence**: `SessionStore` is an abstract Protocol with both `InMemorySessionStore` and `SqliteSessionStore` in P0. SQLite persists the full `RuntimeSession` JSON envelope while keeping `SessionService` as the only mutation owner. Successful writes increment `RuntimeSession.version`; stale writes fail closed instead of overwriting newer state.

## 4. ControlPlane

`ControlPlane` owns the execution envelope and the gate/apply loop. The orchestrator asks control to open a node execution before harness/tool work, then calls it once per agent report; the control plane:

1. Opens `NodeExecution` and returns `execution_id` / `trace_id` correlation.
2. Optionally grants a worker execution lease for runtime-hosted work.
3. Recovers expired leased executions before worker redelivery scheduling.
4. Records tool-call started/completed facts under the active `NodeExecution`.
5. Admits the complete frozen `ExecutionEpisodeOutcome` only when its execution,
   Harness, trace, lease and effect evidence match Control-owned facts.
6. Calls the injected `GateFn`; a missing callable produces a typed
   `unverifiable` fact rather than implicit completion. An evaluator exception
   propagates and nothing is committed (ADR-0015 D6).
7. Commits the admitted outcome, `GateResult`, `TransitionAuthorization`, and
   attempt/node/session transition through one `SessionService` put bound to the
   exact session version evaluated by the gate.
8. Applies a decision on a stop as one session `DecisionFact` (ADR-0015 D3): a
   human submits a typed `HumanDecision` through `submit_decision`, the
   orchestrator through `consume_orchestrator_decision`; both share one admission
   (`gate_routes.ALLOWED_DISPOSITIONS`, the row x actor table: R2 human
   redo/fail_session, R3 orchestrator redo/replace/accept/fail_session, R4 human
   redo/accept/fail_session, R5a orchestrator redo/replace/fail_session, nothing
   on R1/R5) and one apply function. The fact,
   the resolution and a `DECISION` `TransitionAuthorization` referencing the fact
   are written in one put. `accept` executes the halted result's original
   proposal and must list exactly the failed delivery checks in
   `accepted_checks`. Anything else is a zero-write `DecisionRefusedError`. A
   human fact has no round and does not move the orchestrator's returned-facts
   window. Resubmitting the same decision id with the same content is a
   duplicate; with other content, a refusal. `pending_stops` lists undecided stops
   (computed from gates and facts). After a submission the runtime/CLI layer
   re-enqueues the session (`hydramind decision submit`); Control never imports
   the queue.
9. Accepts terminal success only as a typed `SessionTransitionProposal` emitted
   by Orchestration after DAG exhaustion. It names `result_nodes` (the
   orchestrator's complete decision, or a declared recipe's DAG sinks); Control
   validates exact workflow and committed-node evidence and the result nodes,
   derives `summary_output = {node_key: committed output}` from them, produces
   the session-scoped `GateResult`, and writes the terminal session commit once.
10. Emits transition events only after the durable write; observers remain
    projections rather than an alternate state path.

```python
class ControlPlane:
    def __init__(
        self,
        service: SessionService,
        gate_fn: GateFn | None = None,
    ): ...

    async def open_node_execution(
        self, session_id: str, node_key: str, *, trace_id: str | None = None
    ) -> NodeExecution: ...

    async def consume_execution_outcome(
        self, session_id: str, outcome: ExecutionEpisodeOutcome
    ) -> RuntimeDecision: ...

    async def submit_decision(
        self, session_id: str, decision: HumanDecision
    ) -> RuntimeDecision: ...

    async def pending_stops(self, session_id: str) -> tuple[RuntimeDecision, ...]: ...

    async def consume_session_transition_proposal(
        self, session_id: str, proposal: SessionTransitionProposal
    ) -> RuntimeDecision: ...

    async def apply_workflow_revision(
        self, session_id: str, revision: WorkflowRevision
    ) -> RuntimeSession: ...

    async def recover_expired_node_executions(
        self, session_id: str, *, actor: str | None = None
    ) -> tuple[NodeExecution, ...]: ...

    async def record_tool_execution_started(...) -> ToolExecution: ...

    async def record_tool_execution_completed(...) -> ToolExecution: ...
```

`TransitionAuthorization` is an audit binding, not a second state machine.
Callers cannot provide it. `SessionService` creates it only after matching an
immutable node-episode or session `GateResult` (and, for a resumed node, the
stable external gate decision) to the exact proposal and durable identities.
There is no generic apply payload, coercion/defaulting layer, or direct terminal
mutator. Workflow revision remains its own typed control operation; it is not
smuggled through the transition authorization contract.

`ToolExecution` stores the durable execution facts needed for post-crash
diagnosis: `tool_call_id`, `tool_name`, round, redacted arguments, status,
redacted result preview, content length, timestamps, `trace_id`, and
`execution_id`. Optional `metadata` may identify evidence-only origin such as a
subagent id and role, and may include a tool side-effect evidence envelope such
as risk class, side-effect class, dry/live scope, and a deterministic
redaction-safe effect fingerprint. It is not a second control state machine.
The ledger deliberately does not store raw tool payloads or implement
idempotent replay; those require a future artifact/audit store and side-effect
policy.
When orchestration suppresses a duplicate successful tool call inside the same
`NodeExecution`, the duplicate still gets its own `ToolExecution` row and is
marked with `metadata.reused_result=true` plus the source tool-call id. That is
runtime evidence for this execution only, not cross-node/session replay state.

`GateFn` is typed `(session: RuntimeSession, node: NodeState,
outcome: ExecutionEpisodeOutcome) -> Awaitable[GateResult]`. `GateEvaluator`
implementations are side-effect free; only Control consumes the immutable,
proposal-bound aggregate result.

`WorkflowRevision` is the control-layer contract for dynamic planning. It takes
old and revised `WorkflowBlueprint` values plus changed node keys, computes
added/removed/downstream affected nodes, and applies the session mutation through
`SessionService`. Removed nodes are retained as `STALE` so node execution history
remains auditable; changed nodes and their old-graph descendants are moved back
to `QUEUED` when their current status can be safely rerun.

## 5. Ownership Invariants

These are checked by tests and enforced by code review:

1. Only `SessionService` mutates `RuntimeSession` (or its sub-objects).
2. `ControlPlane` calls `SessionService`; it never reaches into the store directly.
3. `OrchestratorAgent` calls `ControlPlane.open_node_execution()` and
   `ControlPlane.consume_execution_outcome()`; it never mutates
   `RuntimeSession` directly or reduces an outcome back to a report.
4. `ExecutionHarness` produces immutable episode contracts but never mutates
   `RuntimeSession`, evaluates gates, or creates transition authorization.
5. Workflow-specific node blueprints live in `WorkflowBlueprint` config, never hardcoded in this module.

## 6. What's Explicitly Out of P0

- **Worker-process liveness / production visibility timeout / production DLQ policy** → P1
- **Distributed lock beyond optimistic session CAS** → P1
- **Distributed stale propagation with lease/CAS guarantees** → P1
- **Gate authority registry** (which agent can trigger which gate) → S3 via `GateEvaluator.applicable_to()`
- **Distributed worker support** → P3

## 7. Heritage Diff vs Reference Project

| Reference (`short-video-maker`) | HydraMind P0 | Action |
|---|---|---|
| `runtime_session_service.py` (~2000 LOC) | `session_service.py` (~400 LOC target) | Drop ORM + lease, keep state machine |
| `orchestration_control_plane.py` (~380 LOC) | `control_plane.py` (~200 LOC target) | Drop `audio_contract`, `_GATE_AUTHORITY` → config |
| `WorkflowSession` ORM model | `RuntimeSession` Pydantic model | Faithful field translation |
| `DEFAULT_NODE_BLUEPRINT` constant | `WorkflowBlueprint` external config | Required parameter |
| `AudioDeliveryGateEvaluator` | (lives in `examples/short_video/` after S6) | Out of framework |
