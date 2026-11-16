# 40 — Orchestration

> Where harness + control + gating come together. The orchestrator is the user-facing entry point that drives a workflow to its terminal state.

## 1. Position in the Stack

```
User code → OrchestratorAgent.run_session(...)
              │
              ▼ for each ready node:
            AgentNodeInvoker (context + mode dispatch)
              │
              ▼ DIRECT or admitted member Agent:
            ExecutionHarness.run_episode(Agent request)
              │
              ▼ ModelProvider + bound tools → raw result/evidence
            Orchestration node binding (report + configured verifier)
              │
              ▼ complete ExecutionEpisodeOutcome
            ControlPlane.consume_execution_outcome(session_id, outcome)
              │
              ▼ (CONTINUE / AWAIT_GATE / FAIL)
            on DAG exhaustion:
            ControlPlane.consume_session_transition_proposal(...)
              │
              ▼ COMPLETE
```

The `OrchestratorAgent` workflow driver above is intentionally thin. It does **not** own state — that's the
control plane's job. It does **not** decide what's a gate — that's gating's job.
It does **not** know how to call a vendor SDK — provider/model access belongs
to `ModelProvider`. The harness runs the model/tool loop and produces execution
evidence. The main Agent owns planning, replanning, delegation choices, and
business decisions to redo or finish; Orchestration implements spawn and native
MAS protocol scheduling. The workflow driver sequences execution and hands
typed proposals to Control. This class alone does not represent the main
Agent's complete decision loop; the current split is described in §7.2.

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
```

`start_session` creates a fresh session from the blueprint. `run_session`
loops until the session reaches a terminal state or a gate halts it.
A halted run continues after a decision is submitted to Control
(`ControlPlane.submit_decision`, or `hydramind decision submit`, which re-enqueues
the session); `run_session` on a session still waiting returns its durable stop as
`AWAIT_GATE`, so a redelivery is acknowledged as still waiting.

## 3. Algorithm

```
loop step 1..max_steps:
    session = control.service.get_session(session_id)
    if session.status in {COMPLETED, FAILED, CANCELLED}: return last_decision
    if session.status is WAITING_GATE: return the undecided stop as AWAIT_GATE
    next_node = first node in topological order with status == QUEUED and all `requires` COMPLETED
    if next_node is None:
        build SessionTransitionProposal from exact workflow identity, every
        committed node transition reference and result_nodes = the DAG sinks in
        blueprint order (declared; fixed by the admitted recipe, not by timing)
        return control.consume_session_transition_proposal(session_id, proposal)
    role_prompt = prompts.lookup(blueprint.node_spec(next_node).role)
    tools = tool_provider.tools_for(next_node) if tool_provider else None
    outcome = await node_invoker.invoke(..., harness=selected_harness)
    decision = await control.consume_execution_outcome(session_id, outcome)
    if decision.kind != CONTINUE: return decision
```

The loop performs ready-node scheduling, Orchestration node execution, and one
Control outcome commit for each node occurrence. DIRECT nodes run one Agent
episode; a SUBAGENT uses the same actual `NodeAttempt` for spawn, Harness,
permitted tools, proof and final outcome. Declared TEAM still admits member turns
through its existing durable interaction until its explicit DAG replacement passes parity. TEAM's parent aggregation adds no model invocation. DAG exhaustion is an Orchestrator decision,
but not a direct state write: the typed session proposal crosses the same gate
authorization and atomic Control boundary. Branching and parallel
execution are P1+ — they extend this loop without changing its shape. In an
autonomous session the orchestrator replans at its ADR-0014 D5 decision points
(no ready and no in-flight node, a declared delivery check failed, decision
rounds near budget), plus ADR-0016's execution-failure route; see §7.2.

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

The active `ExecutionHarness` returns an `ExecutionEpisodeResult`: a raw
`InvocationResult` plus harness identity, model/tool evidence, and trace
references. Its request contains the Agent identity/instructions, messages,
model parameters, allowed tools, optional bound tool executor, and observation
coordinates. It requires no node or `RuntimeSession`.

The harness executes permitted tool calls through the supplied callback, appends
the real tool results, and continues the model loop within `max_tool_rounds`.
With no executor, or after the limit, remaining calls stay in the raw result.
Node report construction happens afterwards in `node_episode.py`:

1. `build_node_report` applies the configured `ReportBuilder` (the default uses
   a JSON object as output when parseable, otherwise `{"text": content}`).
2. It records remaining tool calls as `unexecuted_tool_calls` and binds the
   actual node occurrence, lease, trace, and harness identity.
3. `AgentNodeInvoker` runs the configured node verifier on that report, then
   `node_execution_outcome` assembles the complete `ExecutionEpisodeOutcome`
   for Control, retaining model/tool/verifier evidence and transition proposals.

Users can supply a custom `ReportBuilder` if their workflow needs richer parsing.
The configured verifier runs after the node's Agent execution, not as an extra
model/tool-loop turn. Child report binding preserves its evidence without
running the enclosing task's verifier again. Runtime tool/effect checks and
node verification remain active; separating this binding from the generic
harness does not remove those checks or change their authorization boundaries.

Typed permission facts are carried directly from the execution result to the
Control outcome, independently of report formatting. Task proof records the
producer's actual occurrence identity; binding a report does not rebind old proof.
For SUBAGENT, Control first fixes the original node specification, effective
request digest and actual leased claim in one admission write. The Harness result
is then saved as an immutable, non-authorizing receipt on that same attempt,
with its independently persisted expected digest. Receipt coordinates include
session, node, assignment, execution and trace. Report construction and verification
produce the sole final outcome; only the existing final Gate and Control commit
authorize delivery. A receipt never supplies upstream or main feedback directly.

An interruption after the receipt releases the processing claim and leaves the
same attempt recoverable. Scheduling claims it before normal ready-node or main
decision handling and reruns only report/verifier/finalization. It never spawns
or runs the model or Agent tools again. Before a receipt, interruption still
aborts/requeues the physical attempt and records DISPATCHED effects UNKNOWN in
the same write. Current request, original snapshot, expected receipt digest and
claim are checked before new Agent/effect work; original exact-source DISPATCHED
late completion remains historical bookkeeping. DIRECT retains its existing
no-receipt error/retry semantics.

Control-owned assignments distinguish new work from another physical attempt of
the same work. A legitimate new assignment cannot inherit an old receipt, proof,
effect or refusal. Explicit declared workflow revision may supersede an affected,
interrupted receipt with no live claim in the same revision write; it preserves
that old execution's source facts and gives the new task a new assignment. Live,
missing or corrupt source cannot be forced through this revision path. Declared
TEAM retains its assignment-addressed interaction and turn lease responsibilities;
its substrate has not been retired. See `20-control-plane.md` §2.


Runtime-assembled goal-driven runs supply a `CompositeVerifierRunner`
in which determinism is reserved for SAFETY/BOUNDARY only — `TaskContractVerifierRunner`
(artifact existence) → `ArtifactContainmentVerifierRunner` (artifact-root containment).
No model judgment is gate evidence (ADR-0015 D7): review is an MAS role — a review
node the orchestrator plans (an ordinary node whose output returns to the orchestrator,
which then redoes, replaces or accepts at its next decision point) or the orchestrator
itself at its decision point. The default stack order is
assembled at the runtime edge by `hydramind.runtime_verification`; `runtime.py`
delegates to that boundary and does not own concrete verifier runner ordering. The
rule-based content-quality verifier and the rule repair policy were removed in S97;
verify-good-enough and repair are agent decisions. The quality contract on
`TaskContract.quality_contract` (loaded via `--quality-contract <path.json>`) declares
deterministic obligations only; it forbids unknown fields, so a declared
`semantic_rubric` is refused at parsing, never silently dropped. The
`VerifierFeedbackEvaluator` gate MECHANISM remains (check facts, not a decision); a
failed delivery check is routed by Control's table (ADR-0015 D2).

Direct OrchestratorAgent/GoalDrivenOrchestratorAgent construction does not implicitly
install that default stack: verifier_runner=None means no configured proof producer.
Static/goal initial execution and persisted-session resume validate the actual runner
before task effects. Goal revision validates the exact candidate from the same session
snapshot as its expected_base_digest before Control mutation, retaining stale-base
rejection. Storage-only Control/SessionService admission validates implemented proof
contracts without constructing runners. The configured-runner precondition belongs to
these public runtime entries; it is not a new capability platform for arbitrary bare
provider or direct `HydraMindExecutionHarness` calls. Child execution inside a team
node retains the admitted parent's configuration and existing Gate evidence boundary.

Mandatory numeric/content thresholds and TaskContract acceptance_criteria/negative_cases
currently have no producer and are rejected, never silently rewritten.
GoalSpec constraints/success_criteria remain Agent planning inputs. Mechanical admission
only checks that declared obligations have an activated producer, and Gate still requires
the resulting real proof.

## 7. Native MAS Collaboration

Native multi-agent collaboration is expressed with public contracts under
`hydramind.mas`:

- `AgentSpec` describes one role-bearing participant, including its declared
  tool subset.
- `TeamSpec` describes a declared mechanical roster or an old committed team;
  member ids are unique and may not claim the reserved orchestrator id.
- `CollaborationProtocol` preserves declared mechanics and historical autonomous
  protocol interpretation. Its field is not permission to run a new hub; session
  execution authority is checked separately by Control.
- `SharedWorkspace` is a lightweight scoped identity/metadata marker for a team.
  (Its `artifact_refs`/`memory_refs` fields were removed in S102 — collaboration
  data flows through the interaction's committed messages, not workspace
  references.)

Goal-derived tasks are single-agent assignments (`DIRECT` or `SUBAGENT`),
optionally obtained by pure expansion of a user recipe. Main owns their explicit
initial plan, revisions and completion. A goal task cannot contain `TeamSpec`.
Declared workflows may retain mechanical TEAM/BROADCAST and TEAM/PIPELINE nodes;
they have no autonomous hub. Control's session-scoped execution-authority check
is applied again at execution and effect boundaries, including direct API calls.

The MAS ontology and protocol functions still parse old autonomous TEAM facts.
Their capability set describes representable historical semantics, not permission
to execute a new hub. `NativeTeamExecutor` no longer constructs a hub Agent or
projects new assign/conclude decisions. DEBATE, DELEGATION and VOTE remain outside
the executed envelope. No per-node label can grant autonomous coordination.

The legacy `config.subagents` / `execution_mode="subagent_group"` path was RETIRED
(S98) — it is removed from source and fails closed; a node with an out-of-envelope
collaboration value is rejected by `require_executed_team` before execution. Teams
are expressed only via the native MAS contracts (`TeamSpec`/`AgentSpec`).

`OrchestratorAgent` should stay responsible for ready-node scheduling, harness
episode invocation, and control-plane handoff. Agent model access goes through
`ModelProvider`. Main Agent decisions determine autonomous assignments and
completion; Orchestration implements spawn, member routing, and protocol
advancement under the admitted configuration. The harness executes the resulting
Agent turns with their supplied context and permitted tools, drains tool calls,
and emits evidence. Its composition with collaboration helpers does not make
business coordination strategy a harness replacement choice (ADR-0012/0013).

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

### 7.1 Historical autonomous TEAM facts (new execution retired)

The following describes previously committed ADR-0013 TEAM facts. Readers retain
these source/return-edge/decision checks until M3. They do not authorize a new
hub or worker turn. Old unfinished autonomous TEAMs are not automatically resumed
or converted to declared/leaf execution; their recorded facts and original
in-flight outcome reports remain subject to their existing bindings.

- **Orchestrator-first.** With no decision recorded, only the orchestrator is
  admissible (reserved actor id `ORCHESTRATOR_ACTOR_ID`, run as a child episode
  under the node's role and instructions plus `builtin_prompts/orchestrator.py`).
  It reads the task and every committed message of the interaction.
- **One decision fact.** Its committed content must parse
  (`hydramind.mas.coordination_decision`) to exactly one of
  `{"assignment": {target, instruction, expected_output?, context_refs?}}` or
  `{"conclude": {summary}}`. Control re-parses the same bytes and records a
  `DurableCoordinationDecision` in the same atomic write as the turn; anything
  else (empty, prose, non-roster target, uncommitted ref) is rejected with zero
  writes and fails the interaction. There is no fallback actor.
- **Roster rule.** `assign` names only a member the admitted plan declares; a new
  sub-agent enters only through an admitted workflow revision (`revise_plan`).
- **Assign admits exactly its target**; consumption is derived from that
  sub-agent's COMPLETED turn, never stored. A consumed assign admits only the
  orchestrator again (hub-only return; no sub-agent-to-sub-agent channel).
- **Leaf sub-agents.** A sub-agent's seed is the task input, the orchestrator
  message carrying its assign and that assign's `context_refs` originals,
  verbatim and in order. It cannot carry a decision, cannot end the interaction,
  and cannot spawn or assign: Control rejects any child admission whose
  requesting parent is a child attempt (`SessionService.admit_child_execution`).
- **Return edge.** The sub-agent's `DurableMessage.in_reply_to` is the id of the
  orchestrator message that carried its assign (derived; no new durable field).
- **Conclude-driven completion.** The interaction completes only when the latest
  decision is a `conclude` produced by the last committed turn;
  `CoordinatorOutcome.summary` is that summary. Membership counts never complete
  an autonomous interaction (they remain the declared recipes' rule).
- **Resume from decisions.** A fresh attempt reloads COMPLETED turns and the
  recorded decisions and executes exactly the pending operation: the assigned
  sub-agent, the orchestrator's next turn, or — after a committed conclude — the
  completion commit alone.
- **Safety budget.** Any round/turn cap can only abort the interaction to FAILED;
  it may never fabricate a conclude (see ADR-0008 addendum).

### 7.2 Shared Agent execution and session-main coordination

The session main, DIRECT nodes, and SUBAGENT/TEAM members now use the selected
harness's same initial model invocation and model/tool loop. At **session
scope**, `GoalDrivenOrchestratorAgent` uses `ModelGoalPlanner.initial_plan` /
`revise_plan` for prompt and typed plan handling. `ModelGoalPlanner` supplies an
explicit `AgentSpec(id="orchestrator", role="orchestrator", ...)`, goal/feedback
messages and model parameters to the general `run_episode`; the old
`PlannerJsonInvoker` Provider bypass has been removed. The main retains the
`planner` model route, `POWERFUL` hint and configured `max_tokens` (default
`None`), and emits `orchestrator_planning_completed` with usage on success.
It supplies no tools or bound executor, so this shared loop still makes one
model call for each main decision attempt. Initial planning needs no session
or fabricated node occurrence.

`execution_harness_factory` flows through goal runtime assembly,
`GoalAgentFactory`, and node/member execution. Queue assembly also passes the
configured factory when rebuilding goal agents from durable state; the worker
receives this callable as runtime configuration rather than recovering a
serialized callable from the session. No common Python instance is required.

Autonomous assignments and their next decisions now belong to this session main.
`NativeTeamExecutor` executes only declared mechanical teams. The old node hub's
separate model-call/context path is not executable; historical protocol readers
remain for committed facts (§7.1), not as a second coordination authority.

A `revise_plan` triggered at a decision point (an orchestrator
decision; a human decides R2/R4 stops directly and never invokes it) receives typed, bounded `ReplanNodeFacts`
(`orchestration/goal_repair.py`) read only from Control durable state: the gate's
check facts (`check_id`, category, status, reason_code) and failed verifiers, a capped
node-output summary that excludes the team wire payload, and actual execution,
trace, actor and model-role coordinates from the original specification. The
selected execution is verified against its persisted outcome, Gate, proof and
authorization chain, including legal ACCEPT dispositions. Historical selection
can predate the current task; current upstream delivery additionally requires the
current assignment and specification. Declared TEAM alone retains its bounded
coordinator/turn facts while that responsibility remains unmigrated. A mismatched
stored source raises a state error; no observation, receipt or output cache
supplies missing authority. A formally recorded R2 proof-source uncertainty
remains readable as a diagnostic when the original outcome, proof and typed
UNVERIFIABLE check are still exactly bound; it never authorizes downstream
delivery or an orchestrator disposition. Later corruption remains an error.

The ACCEPTANCE_FAILED and EXECUTION_FAILED triggers consume Control's route row
(`RuntimeDecision.gate_route`, R3 and R5a, ADR-0016). Single-execution delivery
failure is R3/R4 directly; the former child-delivery-refusal to parent-FAIL
conversion is gone. R5a still describes an actual authorized execution FAIL
proposal, never a relabeled delivery check. Main or human disposition remains the
existing fixed table; an accept names exactly the failed delivery checks.

The target is one main Agent owning planning, delegation, member-feedback
interpretation, replanning, and completion decisions, supported by the harness's
execution loop, context handling, permitted tools, evidence, and limits.
Continuity means reconstructible decision context from authoritative state; it
does not require one Python instance or an indefinitely resident context window.
The withdrawn `run_decision_episode` proposal remains withdrawn. Recipe expansion,
assignment identity and single-member execution are reused by the main-authority
migration. Main decision rounds still count existing admitted/refused decision
attempts; worker model/tool rounds do not consume them or create new triggers.
The M2 coordination contract requires joint behavioral acceptance of authority,
feedback, event and recovery responsibilities. M3 separately retires the duplicate
durable substrate under its named parity conditions.
This execution refactor introduces no tools, budgets, decision triggers, or
behavior-specific public entry points.

A session-scope decision round is one model call (PLAN-20261002-001 WP2b,
ADR-0014 D4/D6/D7). The output must be, after stripping outer whitespace, exactly
one JSON object or exactly one ```` ```json ```` fenced block whose body is one
JSON object (`planning_payloads.strict_json_object`); prose around it, several
objects, arrays and other fences are refused. Nothing repairs the output: there is
no same-round JSON or semantic repair call, no extraction of an object from
surrounding text, and no in-call provider retry. A refused `revise_plan` (parse or
admission failure) is a `DecisionRefusedError`: zero writes, the reserved round
stays consumed, and `orchestrator_planning_failed` is emitted; the next round
reserves again. A refused `initial_plan` has no session to charge, so `start_goal`
raises the typed `PlannerOutputError` with no session stored (and emits
`orchestrator_planning_failed`). A provider or other runtime error is not a refusal:
it propagates to the caller (the queue owns redelivery), emits no
`orchestrator_planning_failed`, and a round it interrupted stays consumed. Refusal
reasons are not fed back to the next round.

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
- **Full protocol engine** — S53a/S53b establish typed native MAS specs and a
  collaboration executor bridge. Debate and arbitrated routing are not executed
  (DP-20260815-001); VOTE left the envelope as a mode (ADR-0013, WP4c).

## 10. Heritage Diff vs Reference Project

| Reference | HydraMind P0 | Action |
|---|---|---|
| `orchestrator.py` (2290 LOC) | `agent.py` (~250 LOC target) | Drop video-specific decision logic; that lived in apply_deriver |
| Hard-coded role-prompt strings | `PromptLibrary` config | External, versioned |
| `agents/<role>.py` per role | `WorkflowNodeSpec.role` string lookup | Data-driven |
| Decision graph in code | `WorkflowGraph` topological from blueprint | Declarative |

### User recipe expansion (M2 prerequisite)

`GoalSpec.recipes` contains user-declared `WorkflowBlueprint` values keyed by
blueprint name. Main selects them using `PlanRecipeInstance(recipe_name,
instance_id, entry_requires)`. Initial JSON uses `recipe_instances`; revision JSON
uses `add_recipe_instances` and `cancel_recipe_instances`. `entry_requires` maps
local entry keys to explicit external task keys. Expanded keys use
`instance_id/local_key`; instance ids contain no slash.

`ExecutionPlan.tasks` contains the expanded leaf tasks and `recipe_instances`
contains their typed Control bindings. The expander changes only node keys,
internal dependency keys and explicitly supplied entry inputs. It preserves node
order, leaf TaskContract, tools, execution mode and gate policy. Recipe nodes are
DIRECT or SUBAGENT leaves with the normal canonical task encoding; nested teams
are refused. Goal-level artifact/quality ownership must already be explicit in
its leaf contract. A recipe marker is never inserted into node config, so the
expanded blueprint digest equals equivalent manually declared nodes.

The planner still uses the existing main Agent Harness and admitted decision
rounds. Control checks source fidelity, old bindings and real invalidation at the
commit boundary, including direct API submissions. A refused main rewrite
consumes its reserved round and creates no business revision. Expanded workers
retain their ordinary model/tool/observation loops, effect/lease bindings,
source visibility and authoritative feedback, including after SQLite rebuild.
The recipe prerequisite alone did not retire the old hub. New execution authority
is now restricted as described above; M3 substrate retirement and live acceptance
remain separate.

### Single-member Agent observations

The actual SUBAGENT emits `AGENT_TURN_STARTED` after its Control claim and before
spawn. It emits completed/message observations from its unique final committed
Control facts. A complete, source-valid Agent result with passed legality may be
observed when deterministic delivery fails, with `delivery_authorized=false`;
that observation does not advance the DAG. Execution/legality failure or
unprovable source emits no successful Agent message. Receipt recovery does not
emit another start; reuse after a final commit emits no new success message.
There is no outbox or exactly-once event promise.

The event envelope uses actual execution/trace ids and the admitted actor, while
model role remains the original node role. Ordinary single-Agent detail contains
assignment and delivery facts without fabricated interaction, turn, team or
parent coordinates. The existing detail version and TEAM-specific fields remain
for declared TEAM's producer/consumer in this bounded execution slice; the
planned strict Agent-detail v2 cut awaits that later migration. Tool detail
version is unchanged.

Observation-message memory keys use session/node/actual execution/actor;
standalone events use event id rather than fabricated durable coordinates. The
ordered episode dimension deduplicates execution-or-event/actor/kind. Observation
previews retain F3's ineligible origin, while main and downstream results come
from strict final Control readers. SUBAGENT uses the host's public lease TTL
(default 300 seconds) and heartbeat setting through final commit, with no
internal child lease. Declared TEAM retains its existing member-turn lease until
its separate replacement is proven.
