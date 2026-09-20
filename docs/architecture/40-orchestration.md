# 40 — Orchestration

> Where harness + control + gating come together. The orchestrator is the user-facing entry point that drives a workflow to its terminal state.

## 1. Position in the Stack

```
User code → OrchestratorAgent.run_session(...)
              │
              ▼ for each ready node:
            ExecutionHarness.run_episode(...)
              │
              ▼ uses ModelProvider for model calls
              │
              ▼ build complete ExecutionEpisodeOutcome
            ControlPlane.consume_execution_outcome(session_id, outcome)
              │
              ▼ (CONTINUE / AWAIT_GATE / FAIL)
            on DAG exhaustion:
            ControlPlane.consume_session_transition_proposal(...)
              │
              ▼ COMPLETE
```

The orchestrator is intentionally thin. It does **not** own state — that's the
control plane's job. It does **not** decide what's a gate — that's gating's job.
It does **not** know how to call a vendor SDK — provider/model access belongs
to `ModelProvider`. It does **not** own the tool loop, subagent/team strategy,
or trace/evidence policy — those belong to `ExecutionHarness`. It sequences
these layers and translates harness output into the wire types the control plane
expects.

## 2. Public Surface

```python
class OrchestratorAgent:
    def __init__(
        self,
        provider: ModelProvider,
        control: ControlPlane,
        workflow: WorkflowBlueprint,
        *,
        prompts: PromptLibrary | None = None,
        tool_provider: ToolProvider | None = None,
        execution_harness_factory: ExecutionHarnessFactory | None = None,
        max_steps: int = 100,
    ): ...

    async def start_session(
        self,
        *,
        input_payload: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> RuntimeSession: ...

    async def run_session(self, session_id: str) -> RuntimeDecision: ...

    async def resume_session(
        self, session_id: str, decision: GateDecisionInput | None = None
    ) -> RuntimeDecision: ...
```

`start_session` creates a fresh session from the blueprint. `run_session`
loops until the session reaches a terminal state or a gate halts it.
`resume_session` (optionally with a `GateDecisionInput`) restarts a halted run.

## 3. Algorithm

```
loop step 1..max_steps:
    session = control.service.get_session(session_id)
    if session.status in {COMPLETED, FAILED, CANCELLED}: return last_decision
    if session.status is WAITING_GATE: return AWAIT_GATE (caller must apply_decision)
    next_node = first node in topological order with status == QUEUED and all `requires` COMPLETED
    if next_node is None:
        build SessionTransitionProposal from exact workflow identity
        and every committed node transition reference
        return control.consume_session_transition_proposal(session_id, proposal)
    role_prompt = prompts.lookup(blueprint.node_spec(next_node).role)
    tools = tool_provider.tools_for(next_node) if tool_provider else None
    outcome = await execution_harness.run_episode(ExecutionEpisodeRequest(...))
    decision = await control.consume_execution_outcome(session_id, outcome)
    if decision.kind != CONTINUE: return decision
```

The loop is intentionally simple: ready-node scheduling, one harness episode per
node, one control commit per episode. DAG exhaustion is an Orchestrator decision,
but not a direct state write: the typed session proposal crosses the same gate
authorization and atomic Control boundary. Replanning, branching, and parallel
execution are P1+ — they extend this loop without changing its shape.

## 4. Topological Scheduling

`WorkflowGraph` derives a deterministic ready-node order from `WorkflowBlueprint`:

```python
class WorkflowGraph:
    def __init__(self, blueprint: WorkflowBlueprint): ...
    def topological_order(self) -> tuple[str, ...]: ...
    def ready_nodes(self, session: RuntimeSession) -> list[str]: ...
```

Cycles are rejected at construction. `ready_nodes` returns nodes whose
`requires` are all in `COMPLETED` (or `STALE` for revision flows).

## 5. Prompts as Config

Role prompts live in a `PromptLibrary` — a name → template lookup. Templates
support `{variable}` interpolation against the agent report payload and session
input. The library can be loaded from YAML so prompts are versioned alongside
the workflow blueprint.

```python
class PromptLibrary:
    @classmethod
    def from_yaml(cls, path: str | Path) -> PromptLibrary: ...
    def lookup(self, role: str) -> PromptTemplate: ...
```

This addresses the reference project's `template_manager.py` debt where role
prompts were hard-coded Python strings.

## 6. Output Parsing

The active `ExecutionHarness` returns an `ExecutionEpisodeOutcome` carrying an
`AgentReport` plus typed model invocation, tool, verifier, trace, failure, and
recovery evidence. The default `HydraMindExecutionHarness` builds that outcome
from the existing node-invocation path. The lower-level model invocation returns
free-form `InvocationResult.content` plus structured `tool_calls`; the default
report-building strategy is:

1. If `tool_calls` is non-empty and a `ToolRunner` is configured → execute the calls, feed `ToolResultBlock`s back into the harness, and continue until a non-tool turn or `max_tool_rounds`.
2. If `tool_calls` remains non-empty without a runner → surface the calls as structured output.
3. If `content` parses as JSON → use as `AgentReport.output`.
4. Otherwise → `AgentReport.output = {"text": content}`.

Users can supply a custom `ReportBuilder` if their workflow needs richer parsing.

Runtime-assembled goal-driven runs supply a `CompositeVerifierRunner`
in which determinism is reserved for SAFETY/BOUNDARY only — `TaskContractVerifierRunner`
(artifact existence) → `ArtifactContainmentVerifierRunner` (artifact-root containment) —
followed by the agent `SemanticArtifactVerifierRunner`, which is the default
verify-good-enough decision-maker (it no-ops when the quality contract carries no
`semantic_rubric`, keeping offline runs deterministic). The default stack order is
assembled at the runtime edge by `hydramind.runtime_verification`; `runtime.py`
delegates to that boundary and does not own concrete verifier runner ordering. The
rule-based content-quality verifier and the rule repair policy were removed in S97;
verify-good-enough and repair are agent decisions. The quality contract on
`TaskContract.quality_contract` (loaded via
`--quality-contract <path.json>`) supplies the semantic rubric. The
`VerifierFeedbackEvaluator` gate MECHANISM remains (authorization, not a decision); on a
verifier-failure gate the orchestrator asks the planner agent's `revise_plan` to repair,
bounded only by a deterministic max-iterations safety guard.

Direct OrchestratorAgent/GoalDrivenOrchestratorAgent construction does not implicitly
install that default stack: verifier_runner=None means no configured proof producer.
Static/goal initial execution and persisted-session resume validate the actual runner
before task effects. Goal revision validates the exact candidate from the same session
snapshot as its expected_base_digest before Control mutation, retaining stale-base
rejection. Storage-only Control/SessionService admission validates implemented proof
contracts without constructing runners. The configured-runner precondition belongs to
these public runtime entries; it is not a new capability platform for arbitrary bare
provider or ExplicitSubmitExecutionHarness calls. Recursive child execution retains
the admitted parent's configuration and existing Gate evidence boundary.

Mandatory numeric/content thresholds and TaskContract acceptance_criteria/negative_cases
currently have no producer and are rejected, never silently rewritten as semantic checks.
GoalSpec constraints/success_criteria remain Agent planning inputs. Explicit semantic
rubrics retain Agent judgment; mechanical admission only checks that declared obligations
have an activated producer, and Gate still requires the resulting real proof.

## 7. Native MAS Collaboration

Native multi-agent collaboration is expressed with public contracts under
`hydramind.mas`:

- `AgentSpec` describes one role-bearing participant, including its declared
  tool subset.
- `TeamSpec` groups agents and validates unique member ids plus coordinator
  membership.
- `CollaborationProtocol` describes routing and arbitration policy without
  embedding prompts in code.
- `SharedWorkspace` is a lightweight scoped identity/metadata marker for a team.
  (Its `artifact_refs`/`memory_refs` fields were removed in S102 — collaboration
  data flows through the message-passing kernel seam, peer transcripts, not
  workspace references.)

Goal-derived tasks carry these specs as typed fields (`PlanTaskSpec.agent` and
`PlanTaskSpec.team`). Projection to `WorkflowNodeSpec.config` writes
`mas_agent`/`mas_team` JSON and selects `execution_mode="team"` for teams. A team
executes inside `NativeTeamExecutor`. The static recipes (TEAM/BROADCAST,
TEAM/PIPELINE, VOTE/BROADCAST) advance through the S91 kernel scheduler
(`select_strategy`/`select_next_turn`), each an interpreted `SchedulingStrategy`;
the centralized adaptive recipe (TEAM/COORDINATOR) advances only through the
Coordinator Agent's recorded decisions (§7.1). Node dispatch is type-directed via
`NodeExecutionMode` (no magic-string `execution_mode` sniffing). DEBATE and
DELEGATION stay declared in the ontology but are NOT executed: both fail closed at
`require_executed_team` (PLAN-20260809-001 WP1 / WP2b, D1-a — DELEGATION named the
same hub-and-spoke recipe under a second label).

The legacy `config.subagents` / `execution_mode="subagent_group"` path was RETIRED
(S98) — it is removed from source and fails closed; a node with an out-of-envelope
collaboration value is rejected by `require_executed_team` before execution. Teams
are expressed only via the native MAS contracts (`TeamSpec`/`AgentSpec`).

`OrchestratorAgent` should stay responsible for ready-node scheduling, harness
episode invocation, and control-plane handoff. Direct model calls go through the
fixed `ModelProvider` held by `ProviderExecutionHarnessRuntime`; subagent/team
strategy, member tool filtering, collaboration payload shaping, and member
tool-call draining are execution-harness policy composed from the collaboration
module.

The tool boundary is explicit: if an agent or team member declares tools, the
enclosing task must allow those same tools. Runtime execution filters the tools
handed to each member and fails closed if a raw workflow attempts to request a
member tool unavailable to the node.

Workflow YAML follows the same least-privilege rule. Nodes receive no default
tools unless they declare an allowlist with either top-level `tools` or
`config.tools`:

```yaml
nodes:
  - key: write
    role: writer
    tools: [artifact.write_text]
  - key: review
    role: reviewer
    config:
      tools: [artifact.read_text]
    requires: [write]
```

The runtime normalizes duplicate and padded names, validates that declared tools
exist, and passes only those specs to the harness for the matching node. A
workflow node that omits both declarations receives `[]`, and undeclared tool
calls fail before any tool runner executes.

### 7.1 Centralized adaptive recipe (TEAM/COORDINATOR)

PLAN-20260809-001 WP2 makes the Coordinator Agent's own output the single source
of the trajectory; nothing in Orchestration, Kernel or Control invents a decision.

- **Coordinator-first.** With no decision recorded, only the coordinator is
  admissible. It reads the task and every committed message of the interaction.
- **One decision fact.** A coordinator turn's committed content must parse
  (`orchestration/coordination_projection.py`) to exactly one of
  `{"assignment": {target, instruction, expected_output?, context_refs?}}` or
  `{"conclude": {summary}}`. Control re-parses the same bytes and records a
  `DurableCoordinationDecision` in the same atomic write as the turn; anything
  else (empty, prose, unknown or self target, uncommitted ref) is rejected with
  zero writes and fails the interaction. There is no fallback actor.
- **Assign admits exactly its target** at `producer_turn_index + 1`; consumption
  is derived from that worker's COMPLETED turn, never stored. A consumed assign
  admits only the coordinator again (hub-only return; no worker-to-worker
  channel, no handoff of control).
- **Worker visibility.** A worker's seed is the task input, the coordinator
  message carrying its assign, and the committed messages that assign names in
  `context_refs`, verbatim and in the listed order. A peer's output is visible
  only if the coordinator relayed it (inline or by reference).
- **Return edge.** The worker's `DurableMessage.in_reply_to` is the id of the
  coordinator message that carried its assign (derived; no new durable field).
- **Conclude-driven completion.** The interaction completes only when the latest
  decision is a `conclude` produced by the last committed turn;
  `CoordinatorOutcome.summary` is that conclude's summary. Membership counts
  never complete an adaptive interaction (they remain the static recipes' rule).
- **Resume from decisions.** A fresh attempt reloads COMPLETED turns and the
  recorded decisions and executes exactly the pending operation: the assigned
  worker, the coordinator's next turn, or — after a committed conclude — the
  completion commit alone. No `SchedulingStrategy.next_turn` is consulted; the
  kernel raises `AdaptiveRecipeError` if one is.
- **Safety budget.** Any round/turn cap can only abort the interaction to FAILED;
  it may never fabricate a conclude (see ADR-0008 addendum).

## 8. Ownership Invariants

1. The orchestrator does not write to `SessionStore`. Only `SessionService` does.
2. The orchestrator does not import any vendor SDK. Provider modules under `hydramind.harness` do.
3. The orchestrator does not evaluate gates. Only `GateEvaluator`s do.
4. The orchestrator does not treat provider switching as harness replacement.
5. The orchestrator injects a replaceable `ExecutionHarness` without moving durable state mutation or gate authorization into that harness.
6. The orchestrator owns the decision that an exhausted DAG should complete,
   but expresses it only as `SessionTransitionProposal`; Control validates and
   commits the terminal state.

## 9. What's Out of P0

- **Parallel node execution** — workflow nodes are scheduled one at a time in P0; concurrency is P1.
- **Replanning** — orchestrator does not re-derive the blueprint; that's P2.
- **Full protocol engine** — S53a/S53b establish typed native MAS specs and a
  collaboration executor bridge. Rich protocol execution for
  debate/vote/arbitrated routing is a later slice.

## 10. Heritage Diff vs Reference Project

| Reference | HydraMind P0 | Action |
|---|---|---|
| `orchestrator.py` (2290 LOC) | `agent.py` (~250 LOC target) | Drop video-specific decision logic; that lived in apply_deriver |
| Hard-coded role-prompt strings | `PromptLibrary` config | External, versioned |
| `agents/<role>.py` per role | `WorkflowNodeSpec.role` string lookup | Data-driven |
| Decision graph in code | `WorkflowGraph` topological from blueprint | Declarative |
