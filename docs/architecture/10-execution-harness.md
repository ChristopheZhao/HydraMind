# 10 - ExecutionHarness

`ExecutionHarness` is HydraMind's replaceable agent execution shell. It is not
the model provider, not the queue, and not the durable state owner.

## Current Split

| Layer | Holds fixed on harness swap | Swappable on harness swap |
|---|---|---|
| Provider | `ModelProvider` / `LLMProvider`, role routes, provider credentials, concrete model id | Nothing |
| Harness | General Agent request/result contract, admitted tools and execution limits | Model/tool loop mechanics, in-episode message handling, trace/evidence emission |
| Orchestration | Main Agent's planning/delegation/recovery decision authority, native MAS protocol scheduling and spawn, node report/verifier binding, aggregation, tool registry, task inputs | The injected `ExecutionHarness` implementation for main, nodes, and members |
| Control/gating | `RuntimeSession`, durable interaction state, leases, gate authorization | Nothing |
| Governance | Acceptance taxonomy and authoritative verdicts | Nothing |

Provider switching is model/provider routing. Harness replacement is changing the
execution shell while holding provider/model, task, tools, control, gates, and
orchestration fixed.

Planning, replanning, choosing a member, redoing work, and deciding completion
are responsibilities of the main Agent. The harness supplies the conditions and
controls under which an Agent runs, including the actual model/tool loop; it does
not acquire those business decisions when replaced. Orchestration carries out
admitted delegation and advances the MAS protocol; Control owns durable writes
and gate-authorized transitions. Agent/tool configuration supplied to the harness
does not transfer spawn or coordination authority to it (ADR-0012/0013).

## Built-in Implementation and Injection Boundary

`HydraMindExecutionHarness` is the only built-in `ExecutionHarness`. It runs
the initial model invocation and the subsequent model/tool loop. The
common ReAct-style model → tool-call → observation → model cycle is a capability
of this general loop, not a separate harness identity (ADR-0017).

The `ExecutionHarness` protocol and `execution_harness_factory` remain the
extension boundary: an external implementation can be injected without changing
provider, tools, Control, gates, or orchestration. Factory dependencies are
`provider`, `emitter`, and `max_tool_rounds`; they contain no node invoker or
workflow. Goal runtime assembly supplies the factory to the default main
planner and `GoalAgentFactory`; node and member execution use the selected
harness. Queued goal execution carries the configured factory into reconstructed
agents. It is runtime configuration supplied when assembling the worker, not a
callable serialized into durable session state. Instances may differ while
using the same selected implementation and configuration.

Live acceptance deliberately
accepts only the exact built-in type; an injected or synthetic harness remains
fail-closed `NOT_PROVEN`.

### Deferred capabilities (declared, not implemented)

Context **compaction** is correctly homed on the harness layer
(`ExecutionHarnessRuntime.compact_context` + the `COMPACTION` capability), because
in-episode context management is a harness responsibility — it is NOT on the
provider/model layer. Its implementation is **deferred**: no runtime path requires
it today (the multi-turn loop is bounded by `max_tool_rounds`, so the running
context never grows unbounded in practice), and `supports_compaction=False` gates
it off. `compact_context` therefore fails loud via the capability gate rather than
silently no-op'ing. This declared-but-unimplemented, correctly-placed state is
pinned by `test_runtime_compaction_fails_through_harness_capability_surface` and by
the provider-surface tests that assert the provider exposes no `compact_context`.
When a real long-context need appears, the implementation lands here (optionally
using the `COMPACTOR` route for summarization, with any durable persistence routed
through Control) without moving the capability to another layer.

## Episode Contract

The harness runs one Agent episode through `run_episode`. Its typed request and
raw result live in
`src/hydramind/orchestration/execution_harness.py`.

- `ExecutionEpisodeRequest` carries an `AgentSpec` (identity, role, instructions),
  messages, model route/hint/`max_tokens`, permitted tool specs, optional bound
  tool executor, and `AgentExecutionTrace` observation coordinates.
- `ExecutionEpisodeResult` contains the final raw `InvocationResult`, harness
  identity, model/tool evidence, typed tool-permission violations, and trace
  references. It contains no node
  report, verifier result, or state transition.

The request requires no `RuntimeSession`, workflow node, lease, or fake execution
record. `ModelGoalPlanner` supplies the main's explicit `orchestrator` identity,
goal/feedback prompt, and `planner` route to this same loop; the direct Provider
path and `PlannerJsonInvoker` have been removed. The main retains
`ModelHint.POWERFUL` and the configured `max_tokens` (default `None`). Its request
has no tools or tool executor, preserving one model call per decision attempt.
Initial planning can therefore run before any session exists.

Current prompt construction and opt-in memory retrieval occur in the main/node
context assembly, which supplies the resulting messages to the harness. The
harness calls `ModelProvider`, appends actual tool-call/result messages, emits
execution evidence, and enforces its configured loop limit. Node tool execution
is supplied by an Orchestration-bound callable that preserves Control effect
identity, permission checks, and durable effect accounting.

The default loop checks each returned tool batch before its executor or turn-limit
branch. A batch containing an unpermitted call produces typed facts and no tool
effects or repair invocation. The bound tool capability also checks its immutable
permission set before effects, including when an injected harness invokes it
directly. Its typed batch result separates tool results from permission facts;
an injected harness must return these facts through the episode result contract.
Node binding preserves them independently of a custom report builder. Gate
composition evaluates them as legality facts; Control applies its existing route.

`AgentNodeInvoker` composes node execution around the harness. After the Agent
loop, `node_episode.py` binds the raw result to an `AgentReport`, and the node's
configured `VerifierRunner` checks that report before the adapter builds the
`ExecutionEpisodeOutcome` for Control. Child execution binds its own report and
evidence without rerunning the enclosing node's task verifier. TEAM scheduling
and parent aggregation stay in Orchestration; aggregation itself adds no model
call, and a SUBAGENT parent does not drain the completed child a second time.
Runtime validation remains in place: tool/effect checks run at execution, and
configured node verification runs after the loop. These checks do not transfer
business decisions or gate authorization into the harness.

`ExecutionEpisodeRequest` carries no blanket execution-policy object. The former
empty policy types were retired rather than presented as enforcement (ADR-0017).
`max_tool_rounds=N` permits the initial model invocation plus at most N rounds
of tool execution followed by another model invocation. Reaching the limit
returns the current raw result with any unexecuted calls; the node adapter
records those calls in its report. Reaching the limit is not a runtime error.

This M2-AGENT implementation shares the execution machinery, while session main
and autonomous TEAM coordination still have separate context scopes and
coordination paths. M2-COORDINATION must unify assignments and authoritative
member feedback and retire the autonomous TEAM hub; M3 separately retires the
duplicate durable substrate under its parity conditions. Removing the Provider
bypass alone does not close ADR-0018's full migration. The withdrawn
`run_decision_episode` proposal remains withdrawn.

Spawning sub-agents and team composition belong to Orchestration; sub-agents are
leaves (ADR-0012, ADR-0013). A pass/fail never triggers a retry or repair by
itself (ADR-0014 D8): the orchestrator's resolution or a human decision does.
Harness execution limits do not authorize a new business retry, replan, or
completion decision.

The harness does not own durable authority:

- it does not mutate `RuntimeSession`;
- it does not write queue messages;
- it does not authorize state transitions;
- it does not grade authoritative acceptance.

Those durable writes and verdicts remain in control, queue, gating, and
governance.

## Replay and Acceptance

`MockProvider` and replay fixtures are deterministic test support under
`hydramind.testing`. They can prove local Class 1-3 evidence:

- Class 1: contract/type/invariant checks;
- Class 2: plumbing checks across control, queue, tools, and state;
- Class 3: deterministic replay/fixture regression.

They cannot prove Class 4 or Class 5 acceptance. Live acceptance must use a live
provider, report model/provider identity, report harness identity, and record
not-proven when credentials or network are unavailable.

## Invariants

- Vendor SDK imports stay under `src/hydramind/harness/`.
- Providers expose no subagent, compaction, tool-loop, durable-state, or gate
  authority surface.
- `ExecutionHarness` remains the only replaceable execution shell.
- `HydraMindExecutionHarness` is the sole built-in implementation; ReAct does not
  introduce a second built-in shell.
- Provider switching must not be described as harness replacement.
- Local mock/replay runs must not be described as live-agent or live-MAS
  acceptance.
