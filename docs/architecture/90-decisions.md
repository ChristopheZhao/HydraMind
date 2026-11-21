# HydraMind Architecture — Decision Log (ADRs)

> Architecture Decision Records. Each ADR is immutable once **Accepted**; revisions
> are recorded as new ADRs that supersede the old one. These decisions encode the four
> design positions of `00-overview.md` into enforceable boundaries, and most are
> machine-checked by `tests/contract/test_architecture_invariants.py`. The recurring
> motivation is the production-aged short-video-generation MAS we distilled HydraMind
> from, whose abstraction debts are inventoried in
> `mas_architecture_deviation_inventory_20260323.md`.

---

## ADR-0001 — Harness is a replaceable backend, not a bundled runtime

**Status:** Accepted (P0-S1) · **Corrected by [ADR-0010](#adr-0010--execution-harness-correction-provider-harness-and-replay-are-distinct) (2026-06-18)**

> Correction note: the no-vendor-SDK boundary in this ADR still holds. What is a
> known deviation is the reading that the current `HarnessBackend` *is* the
> replaceable execution harness. In the code it is a model-turn + subagent seam,
> and OpenAI-compatible provider routing plus Mock replay leaked into it. The
> corrected split (`LLMProvider`/`ModelProvider` vs `ExecutionHarness`) is in
> ADR-0010 and `95-execution-harness-correction.md`.

**Context.** The reference project imported `anthropic` directly inside orchestration and
service code. Vendor types leaked into business logic, so the tool loop, model selection,
and retry behaviour were welded to one provider; switching backends or testing without a
live SDK meant editing the orchestrator. This is the "import-anthropic leak" called out in
`00-overview.md` §4.

**Decision.** The agent execution shell — tool loop, context compaction, subagent spawn,
hooks, sessions — lives behind a single `HarnessBackend` boundary (`hydramind.harness`).
All LLM/tool invocation goes through that boundary; no other layer constructs or imports a
vendor SDK. Claude Agent SDK is the first reference backend, with the abstraction designed
for OpenAI Agents SDK, Codex CLI, and self-hosted harnesses. A `Mock` backend ships for
tests. Vendor SDKs stay optional extras (`pyproject.toml` `[project.optional-dependencies]`
`claude`), never core dependencies.

**Consequences.**
- HydraMind orchestrates *on top of* harnesses; the framework owns coordination, the
  harness owns execution mechanics.
- `tests/contract/test_architecture_invariants.py` forbids `import anthropic` /
  `openai` / `claude_agent_sdk` outside `src/hydramind/harness/`; a leak fails CI.
- Backend swap is a config/wiring change, not a code edit. Tests run offline against the
  mock backend.
- Cost: every backend must satisfy the `HarnessBackend` contract
  (`tests/contract/test_harness_contract.py`), so adding a backend is more work up front
  than a direct SDK call.

---

## ADR-0002 — Single-mainline control ownership of `RuntimeSession`

**Status:** Accepted (P0-S2)

**Context.** The reference project grew two parallel mainlines — `orchestrator.py` and a
later `episode_orchestrator.py` — that both mutated runtime state. State transitions raced,
diverged, and were impossible to audit; the dual-mainline bug is the headline entry in the
deviation inventory.

**Decision.** `RuntimeSession` is a typed Source of Truth, and **only the control layer
(`SessionService`, `hydramind.control.session`) mutates it**. Orchestration and planners
*decide* and request transitions; control *writes* them through the gate/apply loop
(`hydramind.control.plane`). There is exactly one mainline; no second orchestrator owns a
parallel copy of state.

**Consequences.**
- Every state change funnels through one auditable place, so transitions are serialized and
  replayable.
- `tests/contract/test_architecture_invariants.py` asserts that only modules under
  `src/hydramind/control/` mutate `RuntimeSession`; a stray write elsewhere fails CI.
- Orchestration stays stateless with respect to SoT — it holds plans and decisions, not
  authoritative runtime state.
- Cost: orchestration cannot take shortcuts by poking session fields directly; it must
  express intent and let control apply it.

---

## ADR-0003 — Prompts and schemas are externalized configuration

**Status:** Accepted (P0-S4)

**Context.** The reference project scattered inline `"You are ..."` system prompts and
ad-hoc JSON schemas through agent code. Prompts could not be diffed, versioned, or A/B
tested independently of logic, and behaviour changes hid inside code changes.

**Decision.** Prompts and structured-output schemas are config, not code. System/role
prompts live in `hydramind.orchestration.builtin_prompts`; schemas live alongside
`GoalSpec`/`ExecutionPlan` and workflow config. Business logic *references* a prompt/schema;
it never inlines persona text.

**Consequences.**
- `tests/contract/test_architecture_invariants.py` runs an AST check that rejects inline
  `"You are"` prompt strings outside `src/hydramind/orchestration/builtin_prompts/`; a
  scattered prompt fails CI.
- Prompts are reviewable and versionable as artifacts, decoupled from the code that uses
  them.
- Cost: adding or tuning a prompt means touching the prompt module/config, a deliberate and
  visible edit rather than a one-line literal.

---

## ADR-0004 — Gating is a first-class typed contract

**Status:** Accepted (P0-S3) · **Amended by [ADR-0015](#adr-0015--gates-report-check-facts-control-routes-by-a-fixed-table-decisions-are-session-facts) (PLAN-20261002-001 G0)**: the second and third Decision sentences are superseded (gates report check facts only; routing is Control's fixed table; HITL, timeouts and LLM review are not gates).

**Context.** In the reference project, quality/policy/HITL checks were optional callbacks
bolted onto the workflow. Whether a transition was authorized depended on whether someone
remembered to wire the callback, and gate outcomes were untyped booleans with no evidence
trail.

**Decision.** Gating is a typed layer (`hydramind.gating`) with explicit artifacts:
`GateContract` (what must hold), `GateEvaluator` (how it is checked), and `GateResult`
(the typed outcome plus evidence). Quality gates, policy gates, HITL gates, timeout gates,
and verifier results are all expressed this way. Other layers **consume** `GateResult`;
state transitions and repair/replan decisions are *authorized by* gate results, not by
ad-hoc inline checks. The reference `audio_delivery_gate_evaluator` becomes the example
implementation (`hydramind.gating.evaluators.example`).

**Consequences.**
- Authorization is data, not control flow: a transition either has a passing `GateResult`
  or it does not, and the evidence is inspectable.
- Gates are independently testable; the evaluator contract is reusable across domains.
- Gate outcomes feed naturally into observability/governance evidence.
- Cost: every authorized transition must produce a real `GateResult`, so "just let it
  through" is no longer expressible without an explicit pass.

---

## ADR-0005 — Agent–queue decoupling; the queue owns no Source of Truth

**Status:** Accepted (P0-S6)

**Context.** Queue/worker code in the reference project accreted business logic and
fragments of orchestration state, so the worker pool became a second place where runtime
truth lived — directly contradicting single-mainline ownership (ADR-0002).

**Decision.** Runtime state is the control layer's typed SoT; the queue
(`QueueAdapter`, `hydramind.queue`) handles **eligibility scheduling only**. It may *read*
the SoT to decide what is runnable, but it never mutates it and holds no business logic or
orchestration state. Celery/Redis sit behind the `QueueAdapter` interface as optional
extras, so the scheduling mechanism is swappable.

**Consequences.**
- The worker pool is stateless with respect to semantic SoT; scaling or replacing workers
  carries no hidden state.
- Per the single-ownership table in `00-overview.md` §2, the queue is read-only on SoT;
  any mutation belongs to control (ADR-0002, enforced by
  `tests/contract/test_architecture_invariants.py`).
- The queue backend (in-memory, Celery, etc.) can change without touching orchestration or
  control.
- Cost: the queue cannot "fix up" state inline; it must surface eligibility and let control
  act.

---

## ADR-0006 — Goal-driven primary input; YAML workflows are recipes

**Status:** Accepted (P0-S4)

**Context.** Workflow-first frameworks (and the reference project's YAML pipelines) treat a
hand-authored DAG as the conceptual source of planning truth. That couples *intent* to a
specific *topology*, making goals hard to re-plan and repair when reality diverges from the
recipe.

**Decision.** The primary user input is a `GoalSpec`, which a planner turns into an
`ExecutionPlan` (`hydramind.orchestration`). YAML workflows remain first-class but
demoted to **reusable recipes and test fixtures** — useful starting topologies, not the
conceptual source of planning truth. Planning, repair, and replan operate over the goal and
its derived plan.

**Consequences.**
- The planner can derive, repair, and replan an `ExecutionPlan` from a `GoalSpec` instead
  of editing a static DAG.
- YAML recipes still load and run, giving a deterministic, reviewable on-ramp and stable
  test fixtures.
- Gate-driven repair/replan (ADR-0004) acts on the plan derived from the goal, closing the
  loop between intent and execution.
- Cost: a planner must exist and be trusted; for trivial fixed pipelines the goal→plan
  indirection is more machinery than a raw YAML run.

---

## ADR-0007 — Agent-native actor/message kernel; the scheduled unit is the agent interaction

**Status:** Accepted (PLAN-20260604-001 / S90) · **Amended by [ADR-0013 (Centralized MAS)](#adr-0013--centralized-mas-one-orchestrator-hub-two-orchestration-modes) (2026-09-27)** · **Amended by [ADR-0014](#adr-0014--one-loop-one-substrate-the-orchestrators-plan-is-the-assignment-stream) (2026-10-05)**

> Amendment note (PLAN-20260809-001 WP4a/WP4b): durability lives ONLY in
> Control's `Durable*` models (`control/interaction_state.py`); the in-memory
> `Interaction`/`Turn`/`Message` entities and the `hydramind.kernel` package were
> deleted, and "kernel" is retired as a term. The scheduled unit stays the team
> interaction, driven by the session orchestrator (declared recipe or its own
> `assign`/`conclude` turns); protocol semantics are the pure functions of
> `hydramind.mas.protocol_semantics`, which Orchestration proposes with and
> Control re-checks. "Coordinator/delegation/debate modes" below are historical
> wording: who-acts-next is the orchestrator's decision in autonomous mode and the
> declared order in declared mode.

**Context.** HydraMind was distilled from a linear pipeline tool and its kernel models work
as a DAG of single-agent task nodes: the node is simultaneously the unit of scheduling,
state, authorization, observability, and memory (`session_id, node_key`). Multi-agent
collaboration was retrofitted as opaque subroutine behavior *inside* one node
(`NativeTeamExecutor.invoke` — a fixed `for member in team.members` single-pass fan-out
where members never read each other's output). The systemic root-cause analysis
(assessment `EVAL-20260604-003-native-mas-architecture-rootcause`, in the maintainers'
internal dev-notes) found, across
five independent architecture axes, that `agent`/`message`/`turn`/`vote`/`arbitration`/
`workspace` have no representation in the state model, control/gate plane, observability, or
memory, and that the rich `mas/contracts.py` ontology (modes/topologies/aggregation/
arbitration) is consumed by zero runtime branches. This is a model mismatch, not a missing
feature: the kernel cannot express scheduled, governed agent interaction. All five axes were
judged `kernel_redesign`.

**Decision.** HydraMind's runtime kernel becomes **agent-native**: `Agent`, `Message`, and
`Turn` are first-class, durable, control-owned, scheduled entities, and the unit the
top-level scheduler reasons about is the **agent interaction**, not an opaque node. A plain
task node degrades to a single-member interaction, unifying the two former layers under one
message-driven scheduler. `CollaborationProtocol` is an *interpreted* policy that drives
turn routing and locates arbitration points (type-directed dispatch, not magic-string
config sniffing). The **agent (LLM via `HarnessBackend`) is the core decision driver**:
planning, verification, and repair are harness invocations; deterministic Python rule-base
logic that *substitutes for agent intelligence* (`StaticGoalPlanner`, `FallbackGoalPlanner`,
rule-based content verifiers, `goal_feedback` repair policies) is removed. Determinism is
retained only for **safety/boundary** concerns: harness boundary, tool sandbox,
artifact-root containment, schema/contract validation, capability and queue/DLQ semantics.
Offline determinism is preserved by **MockBackend record/replay** of agent decisions rather
than rule-based planners.

This ADR refines, and where they conflict supersedes, the node-centric reading of ADR-0006:
the goal→plan path is retained, but its conceptual runtime unit is the agent interaction.
ADR-0001 (harness boundary) and ADR-0002 (single-writer control) **continue to hold**; the
opaque parent→child subagent contract is relaxed *only within an interaction* so members can
read each other's messages, exposed as a typed `HarnessBackend` interaction primitive — no
vendor SDK leaves `hydramind.harness`, and all interaction state is written solely by the
control layer.

**Consequences.**
- Agent interactions are observable, gateable, replayable, and memorable at interaction
  granularity; `MemoryScope.AGENT` is activated and agent/message/turn/handoff/vote become
  first-class observability events.
- Every advertised `CollaborationMode`/topology/aggregation/arbitration value is either
  executed by the kernel or removed; a lock-step contract test asserts the dispatch table
  covers the advertised enum surface (no dead-contract re-accumulation).
- The control plane authorizes interaction transitions (turn/vote/handoff/coordinator) via
  typed apply intents and `GateResult`; "just let it through" stays inexpressible (ADR-0004).
- Cost: a kernel rewrite, staged additive-primitives → one vertical slice → node migration →
  rule-base removal, each sprint checkpoint-gated; offline tests depend on recorded agent
  decisions, so fixtures must be captured and maintained.
- The rewrite is sequenced by `PLAN-20260604-001` (S90–S102).

---

## ADR-0008 — Decision authority is the orchestrator agent; cross-cutting guarantees are layer responsibilities, not a state machine

**Status:** Accepted (PLAN-20260604-001, clarifies ADR-0007) · **Amended by [ADR-0014](#adr-0014--one-loop-one-substrate-the-orchestrators-plan-is-the-assignment-stream) (2026-10-05)** · **Amended by [ADR-0015](#adr-0015--gates-report-check-facts-control-routes-by-a-fixed-table-decisions-are-session-facts) (PLAN-20261002-001 G0)**: the gating layer reports check facts and authorize / not authorize only, and expresses no routing.

**Context.** While sequencing the agent-native rewrite (S91→S92) the question arose: if
HydraMind is native multi-agent, why keep a *state machine* at all? The term conflates two
orthogonal concerns: (1) **decision authority** — who decides what happens next — and (2)
**durable state + cross-cutting guarantees** — replay, recovery, audit, safety. The owner's
position: a centralized MAS is fine, and orchestrating work as a *dynamic DAG* is fine; the
defining requirement is that decisions are produced by an **orchestrator agent** (which may
plan and dynamically re-plan that DAG), not by a deterministic state-machine / rule matrix.
Replay, recovery, audit, and safety gating are **not** properties of a decision state
machine — they are responsibilities distributed across the runtime, control, gating, and
governance layers, operating on durable state those layers own. (Durable state must still
exist *somewhere* for replay/recovery — but as a layer-owned substrate, never as a brain
that drives behavior.)

**Decision.**
- **Decision authority is agent-driven.** The orchestrator is a native agent that plans and
  dynamically re-plans the work graph (a dynamic DAG of tasks / agents / interactions). The
  DAG is an agent-produced artifact, not a hardcoded prescriptive transition matrix.
  Adaptive decisions — plan/replan, repair, verify-good-enough, and who-acts-next in
  delegation/debate/coordinator modes — are produced by agents through `HarnessBackend`.
  Structural recipes a user *declares* (DAG edges, broadcast/pipeline topology) are config,
  not decisions.
- **No deterministic rule engine substitutes for an agent decision.** Rule-base that
  *decides* (`StaticGoalPlanner` synthesis, `FallbackGoalPlanner`, `goal_feedback` repair
  policies, magic-string collaboration dispatch) is removed. Determinism remains only for
  mechanism and safety/boundary.
- **Cross-cutting guarantees are layer responsibilities, not state-machine features:**
  runtime layer → durable execution / replay; control layer → single-writer durable
  recording, lease / recovery; gating layer → safety/boundary authorization (`GateResult`);
  governance + observability → audit evidence. `RuntimeSession` is the substrate these
  layers operate on, not a decider; control **records** agent-driven events and does not
  choose business flow.

**Consequences.**
- ADR-0002's single-writer rule continues, with its purpose stated as **durability and
  audit, not decision**. ADR-0004 gates continue as **safety/governance authorization**, not
  a decision engine.
- S92+ are reframed: control-owned "interaction state" is an **append-only recording** of
  agent-driven message/turn/handoff/vote events, not a new decision state machine. The
  agent-driven orchestrator/planner is the spine; deterministic planners/verifiers/feedback
  policies are deleted in favor of agent-driven replacements.
- This sharpens ADR-0007; S90 (dead-surface freeze) and S91 (kernel vocabulary) remain
  valid under the clarified framing.

**Addendum — centralized coordination (PLAN-20260809-001 WP2, 2026-09-11).**
WP0R proved the TEAM/COORDINATOR trajectory was fixed by the scheduler and the declared
member order — the Coordinator Agent's output had no causal channel. WP2 closes that
root cause under this ADR's split of decision vs. recording:

- **The decision fact is Agent-produced, Control-recorded.** The coordinator's committed
  content parses to `assign(target, instruction, expected_output?, context_refs?)` or
  `conclude(summary)`; Control validates the SAME bytes and appends a
  `DurableCoordinationDecision` in the same atomic write as the producing turn. Control
  never generates a decision from turn counts, membership or a `GateResult`; a missing or
  malformed decision is refused with zero writes. Admission, completion and resume read
  that fact — they do not choose.
- **Hub-only, no handoff.** An `assign` transfers work, not control: the worker's return
  goes back to the coordinator (`in_reply_to` its assign), a worker never reads a peer
  unless the coordinator relays it (inline or `context_refs`), and no worker can end the
  interaction. Handoff, escalate, peer messaging, judge/human arbitration and Debate are
  deliberately not implemented; DELEGATION left the executed envelope as a duplicate label
  of this recipe (D1-a), DEBATE stays deferred (DP-20260815-001).
- **Safety budget aborts to FAILED — a deliberate divergence.** Magentic-One / Microsoft
  Agent Framework "force a final answer" when the round budget is exhausted. HydraMind
  does not: a budget or an inadmissible coordinator turn lands the interaction in FAILED.
  A fabricated conclude would be a runtime-invented decision, which this ADR forbids;
  completion is only ever the coordinator's recorded `conclude`.
- **Stall / replan stays Agent reasoning.** Whether a worker's return is good enough,
  whether to re-assign, relay or conclude is the Coordinator Agent's content, produced in
  its next turn. Control keeps no stall/replan ledger and no progress FSM: recording that
  would turn Control into a planning state machine, which this ADR rules out.

---

## ADR-0009 — The agent-native kernel rewrite is complete (S92–S102)

**Status:** Accepted (PLAN-20260604-001, S92–S102 closed 2026-06-06) · **Corrected by [ADR-0010](#adr-0010--execution-harness-correction-provider-harness-and-replay-are-distinct) (2026-06-18)** · **Amended by [ADR-0013 (Centralized MAS)](#adr-0013--centralized-mas-one-orchestrator-hub-two-orchestration-modes) (2026-09-27)**

> Amendment note (PLAN-20260809-001 WP4a/WP4b): the executed envelope
> (`hydramind.mas.capability.EXECUTED_*`) is the SINGLE source of what runs;
> a value the ontology declares but the envelope does not list (DEBATE,
> DELEGATION) fails closed at projection, workflow admission and the executor.
> The S94/S95/S100 "kernel scheduler / `SchedulingStrategy`" dispatch below no
> longer exists: dispatch is `hydramind.mas.protocol_semantics` (one pure
> function per concern over `(orchestration, topology)` / aggregation), and the
> member-led COORDINATOR topology left the envelope in favour of the explicit
> `CollaborationProtocol.orchestration` mode. The invariant-guard sentence
> "the executed-capability envelope equals the full advertised surface and the
> kernel dispatch table is lock-step" reads: the envelope equals the enums minus
> DEBATE/DELEGATION, and `tests/contract/test_protocol_semantics_invariants.py`
> guards that every executed recipe resolves through `protocol_semantics`.

> Correction note: the kernel/contract work recorded below landed, but the
> framing "rewrite complete / reliable delivery proven" overclaims. (1) The
> DoD-2 capstone and offline `MockBackend` record/replay are **plumbing/replay
> evidence, not live-agent or live-MAS acceptance** — no model decides. (2)
> `HarnessBackend` remains a model-turn seam, not the replaceable execution
> harness. (3) `Interaction`/`Turn`/`Message` are advanced in memory; durable,
> control-owned, lease/recovery-capable interaction state is **not** yet
> realized. See ADR-0010 and `95-execution-harness-correction.md` §5.

**Context.** ADR-0007/0008 set the target: an agent-native actor/message kernel where
decision authority is the orchestrator agent and the layers record/recover/audit/gate
without deciding business flow. PLAN-20260604-001 executed that target in staged,
checkpoint-gated, test-green sprints. This ADR records the realized end state so the
codebase, the invariants, and the docs agree.

**Decision (what was realized).**
- **S92 control-as-recorder** — control records agent-driven outcomes; it no longer scans
  `all_terminal` or invents session completion itself. S3 later replaced the
  direct terminal recorder with
  `ControlPlane.consume_session_transition_proposal`: the orchestrator decides
  that the DAG is exhausted, while Control validates the typed proposal,
  session-scoped `GateResult`, and committed-node evidence in one atomic write.
- **S93 harness interaction primitive** — the `parent_context.seed_messages` seam is honest
  across all backends; input-keyed `MockBackend` record/replay is the offline-determinism
  backbone; backend capability declarations are honest.
- **S94/S95/S100 kernel scheduler** — collaboration runs through the S91 kernel scheduler as
  scheduled agent turns; `CollaborationProtocol` is an interpreted, type-directed
  `SchedulingStrategy` covering BROADCAST/PIPELINE/COORDINATOR/DEBATE/VOTE/DELEGATION with
  real aggregation (COLLECT/COORDINATOR_SUMMARY/VOTE) and gate-authorized arbitration
  (COORDINATOR/MAJORITY). The MAJORITY/VOTE tally is deterministic counting *over agent
  votes* (mechanism), not a rule decision.
- **S96/S97 agent-driven brain** — `StaticGoalPlanner`/`FallbackGoalPlanner` and the
  rule-based content verifier + `VerifierFeedbackRepairPolicy` are deleted; the planner agent
  and the semantic verifier are the only planning/verify-good-enough deciders; repair is the
  planner agent's `revise_plan`. Determinism remains only for safety/boundary (artifact
  existence, artifact-root containment, schema).
- **S98 typed node dispatch** — `NodeExecutionMode` + a dispatch table replace magic-string
  `execution_mode`; the legacy `subagent_group` path is removed.
- **S99 observability/memory first-classing** — agent/message/turn/handoff/vote are
  first-class observation events; `MemoryScope.AGENT` has production writes; episode
  projection carries the who-acted-next agent dimension.
- **S101 DoD-2 proof** — `examples/native_team/` runs a medium-complexity native team
  end-to-end and delivers a verified artifact reproducibly offline.
- **S102 final sweep** — `ApplyPayload`/`PolicyEvaluator` removed; governance is audit
  evidence (no auto-approval decision); `SharedWorkspace` artifact/memory refs removed so
  every declared collaboration capability is executed-or-removed.

**Invariant guard set (enforced by `tests/contract/test_architecture_invariants.py`).**
No vendor SDK outside `harness/`; only `control/` mutates `RuntimeSession`; prompts are
config; control's apply path records no session-completion decision; no rule planner
(`StaticGoalPlanner`/`FallbackGoalPlanner`), no rule verify/repair
(`ContentQualityVerifierRunner`/`VerifierFeedbackRepairPolicy`), no `subagent_group`, and no
`ApplyPayload`/`PolicyEvaluator` may re-accumulate in `src/`; node dispatch is the typed
table (no `execution_mode` string ladder); the executed-capability envelope equals the full
advertised `CollaborationProtocol` surface and the kernel dispatch table is lock-step with it
(the freeze guard still fails closed for any future out-of-envelope value).

**Consequences.** ADR-0001/0002/0003/0004/0007/0008 all continue to hold and are now
machine-guarded. Both Definition-of-Done conditions are met: the native-agent architecture
is implemented (DoD-1) and reliable delivery is proven (DoD-2). Future capabilities
(workspace shared-state, live-backend tool loops, concurrency for independent turns) are
deliberately out of this plan and should be added with their own execution + invariants.

---

## ADR-0010 — Execution-harness correction: provider, harness, and replay are distinct

**Status:** Accepted (PLAN-20260618-001, 2026-06-18). Corrects ADR-0001's
"`HarnessBackend` is the replaceable harness" reading and ADR-0009's
"rewrite complete / reliable delivery proven" claim. ADR-0001's no-vendor-SDK
boundary and ADR-0002's single-writer control rule continue to hold.

**Context.** A multi-agent architecture quality review (basis:
[`95-execution-harness-correction.md`](95-execution-harness-correction.md))
found that HydraMind's headline differentiator sat on the wrong abstraction. The
project treated "do not leak vendor SDKs upward" as equivalent to "replaceable
harness", then let provider adapters and mock fixtures occupy the harness slot.
Concretely: `HarnessBackend` is mostly a model-turn + subagent seam;
`OpenAICompatibleBackend` mixes provider routing/wire translation with harness
capabilities and subagent handling; `MockBackend` is deterministic replay treated
as a runtime backend and acceptance path; native MAS interaction runs under a
workflow node with in-memory `Interaction` aggregates and a metadata projection,
not durable schedulable state; and runtime-influencing memory/trace/repair/
protocol outcomes lack typed ownership.

**Decision.**
- **Provider replacement is not harness replacement.** Model/provider access
  (`LLMProvider`/`ModelProvider`) — provider/model identity, endpoint/transport,
  context limits, usage/cost, response parsing, role/profile routing — is a
  separate contract from the `ExecutionHarness`. Provider classes must not expose
  subagent/interaction/compaction/recovery capability flags.
- **`ExecutionHarness` operates on an execution episode, not one model turn.** It
  owns context/memory policy, prompt/message driving, tool loop and permissions,
  evaluator/gate integration, trace/evidence emission, budget/timeout/recovery,
  and subagent/team strategy. **The harness proposes outcomes and emits evidence;
  Control owns durable state transitions.**
- **Replay is test evidence, not agent execution evidence.** `MockBackend`
  record/replay survives only as `ReplayFixture`/`hydramind.testing`/test-double
  support with explicit non-agent semantics; it is removed from representative
  runtime selection and from acceptance language.
- **Durable runtime-influencing state needs an owner.** Prompt-affecting memory,
  repair-budget authority, protocol vote/coordinator/debate outcomes, and native
  MAS interaction state each need an authoritative owner, versioning/append
  semantics, crash/restart semantics, and idempotency rules. Protocol outcomes
  must be typed and canonical — equivalent model wording must not change a
  majority outcome unless the typed vote/evaluator result differs.
- **Acceptance reports by `task + model/provider + harness + evaluator`**, split
  into contract / plumbing / replay / live-agent / live-MAS classes (see
  `95-...` §9). Offline replay is never reported as live acceptance.
- **External Agent SDK adapters are not a near-term core direction.** The current
  Claude SDK backend is thin and does not own HydraMind's tool loop/state;
  expanding it to own sessions/tools/recovery would conflict with the
  `ExecutionHarness` and is out of scope unless a precise integration contract
  keeps HydraMind state, tools, gates, traces, and recovery authoritative.

**Consequences.**
- The refactor is sequenced by `PLAN-20260618-001` (S0 truth-surface freeze →
  provider/harness split → typed `ExecutionHarness` contract → stable
  evidence/protocol outcomes → runtime-state ownership → durable native MAS
  interaction → replay separation → live acceptance).
- `tests/contract/test_architecture_invariants.py` and new contract tests will
  guard: provider contracts expose no subagent/interaction/compaction/recovery;
  `ExecutionHarness` inputs/outputs are typed; cross-layer event detail is
  versioned; protocol outcomes are typed and canonicalized.
- Cost: `OpenAICompatibleBackend` is split or retired from the core harness
  boundary; durable interaction state is additive new work; acceptance must be
  rebuilt; docs and acceptance language are frozen first (S0) so later slices do
  not optimize against the old promise.

---

## ADR-0011 — HarnessBackend retired; ExecutionHarness is the replaceable shell

**Status:** Accepted (PLAN-20260619-001 N5, 2026-06-19). Implements ADR-0010's
provider/harness split and supersedes active use of the old backend boundary. ·
**Amended by [ADR-0017](#adr-0017--one-built-in-execution-harness-react-is-loop-capability) (2026-10-24)**

> Historical scope note: the second implementation and N4 swap proof below record
> the 2026-06 state. ADR-0017 retires that implementation; the provider split,
> replaceable protocol, factory boundary, and replay/live distinctions remain.

**Context.** PLAN-20260619-001 N1-N4 completed the code-side correction:
provider access is `ModelProvider`; episode execution is `ExecutionHarness`;
production source no longer defines the old backend abstraction; and a second
multi-turn harness (`ExplicitSubmitExecutionHarness`) proves harness replacement by
running the same native-team path with provider, tools, control, gates, and
orchestration held fixed.

**Decision.**
- The retired backend boundary is not an active extension contract. Its old
  architecture page is a tombstone that points to `10-execution-harness.md`.
- `ModelProvider` / `LLMProvider` is the only provider/model access seam.
  Provider switching (DeepSeek/Kimi/GLM or `--provider mock`) is model routing,
  not harness replacement.
- `ExecutionHarness` is the only replaceable execution shell. The active
  implementations are `HydraMindExecutionHarness` and `ExplicitSubmitExecutionHarness`;
  both must remain multi-turn/tool-loop capable.
- Mock/replay support lives in `hydramind.testing` and can prove Class 1-3
  contract/plumbing/replay evidence only. It must not be described as
  live-agent or live-MAS acceptance.
- Live Class 4/5 acceptance must report task, provider/model, harness identity,
  evaluator, and success/failure. If credentials or network are unavailable, the
  evidence state is not-proven, not silently passed.

**Consequences.**
- Public/operator docs must use `--provider mock` for deterministic local runs
  and avoid presenting mock replay as a representative runtime harness.
- Truth-surface checks fail active claims that reintroduce the old backend
  boundary, `--backend mock`, mock replay as live acceptance, or provider
  switching as harness replacement.
- Historical ADR/correction text may keep old terms as record, but active
  extension docs and acceptance surfaces must point to the provider/harness split
  above.

---

## ADR-0012 — Narrow-harness stance: harness is a data-plane executor; spawn is orchestration

**Status:** Accepted (2026-06-21, user-confirmed). Refines ADR-0010/0011 and the
broad single-agent-envelope reading in `RESEARCH-20260619-replaceable-harness.md`
§0.4 / PLAN-20260619-001: it narrows the harness on ONE point — subagent
spawn/instantiation — and adopts `96-agent-layering-and-harness-synthesis.md` as
the authoritative layering synthesis (supersedes `95-execution-harness-correction.md`
where they conflict). · **Amended by [ADR-0014](#adr-0014--one-loop-one-substrate-the-orchestrators-plan-is-the-assignment-stream) (2026-10-05)** ·
**Amended by [ADR-0017](#adr-0017--one-built-in-execution-harness-react-is-loop-capability) (2026-10-24)** ·
**Amended by [ADR-0018](#adr-0018--main-agent-behavior-and-harness-execution-boundary) (2026-10-24)**: configuration does not confer business delegation authority.

> Historical scope note: the alternate-harness rename and the retained empty
> policy knobs below are historical. ADR-0017 removes both while preserving the
> narrow data-plane and orchestration-owned spawn boundaries.

**Context.** Two project layering docs diverged on how broad the harness is. The
broad reading (Harness-Bench 2605.27922, AHE 2604.25850) has the harness OWN
subagents; the narrow reading (HuggingFace glossary; Faramesh 2601.17744
propose-vs-commit; control/data-plane consensus) makes the harness a pure
data-plane executor that proposes/requests and never commits durable state or
spawns. They reconcile on ~everything (propose-vs-commit, control owns durable
state, gates first-class, scaffold = behaviour config, loop ⊂ harness); the live
conflict was **subagent spawn ownership**.

**Decision — adopt the narrow harness with a config/instantiation reconciliation:**
- **Harness = data-plane executor.** It runs the single-agent loop, calls the
  model, dispatches tools, produces side effects, is configured by Scaffold, and
  EMITS proposals + evidence + **delegation requests**. It never commits durable
  state and never spawns/instantiates agents.
- **Spawn/instantiation belongs to Orchestration**, recorded durably via Control
  (durable interaction + turn-lease), so a crashed MAS resumes from authoritative
  state. The spawned sub-agent runs through its OWN harness (recursive two-scale,
  96 §5).
- **Reconciliation (resolves the broad-vs-narrow tension):** the harness owns
  sub-agent *configuration/policy* (which member, tools, instructions — Scaffold /
  `AgentSpec`) and emits the delegation request; Orchestration owns the *spawn act*.
  AHE's "harness owns sub-agents" is read as *configuration*, not runtime
  instantiation, so the broad sources are not contradicted.
- **Scaffold** is a first-class NAMED behaviour-config layer fed to the harness —
  NOT an independent swap axis. The replaceable axis is the harness (vs the fixed
  model); scaffold elements are components within it. (Closes the earlier, retracted
  "scaffold as independent swap axis" framing.)

**Three-dimension rationale.**
- *Frontier:* rests on the genuinely-settled control/data-plane split (IBM/ETCLOVG/
  Futurum; roots in networking/K8s, not 2026 preprints), and is consistent with
  Macedo 2606.10106 / LangChain *Anatomy* placing subagent spawning in Orchestration.
  The contested, future-dated 2026 citations are weighted BELOW this consensus.
- *Project requirements:* HydraMind's value is durable, recoverable, control-owned
  native MAS; that requires spawn to be a control-owned durable event, not an
  in-harness ephemeral tool-call — which is exactly the narrow stance.
- *Project fit:* the code is already ~narrow (harness emits `proposed_transitions`
  only; durable interaction/turn-lease are control-owned). The sole inconsistency is
  that `spawn_subagent` sits on the harness surface (`ExecutionHarnessRuntime`),
  called from orchestration — a placement smell, not a durability bypass.

**Honest calibration.** This is a deliberate MINORITY/normative choice against the
mainstream SDK "loop-spawns-via-tool" model (Claude Agent SDK, OpenAI handoffs,
CrewAI delegation) and against Golem's fused runtime. Chosen because HydraMind
optimises for persistence/recovery/control-ownership, not for SDK-ecosystem
familiarity; integrations with loop-spawn SDKs need an adapter layer.

**Consequences.**
- **Phase-2 (bounded refactor):** relocate `spawn_subagent` off the harness surface
  onto orchestration; the harness emits a typed delegation request; orchestration
  instantiates via Control. Verify whether trackB's current call path is a true
  ownership bypass or only a naming/placement issue, and pin the result with a
  contract test in `tests/contract/test_architecture_invariants.py`.
- `96-agent-layering-and-harness-synthesis.md` is the active layering vocabulary
  (control/data plane master cut + four judgment questions); `95-…-correction.md`
  is superseded where it conflicts.
- **Phase-2 binding item DONE (PLAN-20260622-001):** `spawn_subagent` relocated off
  the harness surface onto the orchestration-owned `SubagentSpawner`; pinned by
  `test_spawn_is_orchestration_owned_not_on_harness_surface`.
- **Related Phase-2 residual closure (PLAN-20260623-001, tracked in `96` §10 — NOT
  scoped by this ADR):** the load-bearing-policy residual was closed by TRIM —
  `ExecutionHarnessPolicy`'s inert `*_ref` carrier fields were dropped, keeping the
  self-contained knobs as the legitimate typed expression of harness-owned policy
  (ADR-0010 §F), pinned by the no-`*_ref` contract guard
  `test_execution_harness_policy_carries_no_unresolved_ref`.
- **Rename note (2026-06-27, PLAN-20260627-001):** the alternate proof harness was
  renamed `ReActExecutionHarness` → **`ExplicitSubmitExecutionHarness`** (and its
  per-member strategy `ReActMemberTurnStrategy` → `ExplicitSubmitMemberTurnStrategy`,
  label `react` → `explicit-submit`). Rationale: the swappable axis is the *harness*
  (vs the fixed model); a harness must therefore be named after what genuinely
  *varies* at the壳层 — its loop granularity (single action vs batch tool-drain) and
  termination contract (explicit submit vs empty-tool-call stop). "ReAct" names an
  *agent reasoning paradigm* that is portable across harnesses (any harness can host
  a ReAct-prompted agent; it is Scaffold/config, not a harness identity), so naming
  the壳 after it mis-attributed an invariant to the replaceable seam and re-imported
  the agent-paradigm baggage the narrow stance separates out. Pre-rename docs/records
  (PLAN-20260619/0621/0623, SHO-20260622, ACC-20260621, and the internal memory trail)
  keep the old name as historical record; this note is the provenance pointer.
- No code changes land under this ADR itself; it records the stance and scopes the
  Phase-2 work.

---

## Conventions

- **Status values:** `Proposed` → `Accepted` → `Superseded by ADR-NNNN` (or `Deprecated`).
- **Immutability:** Accepted ADRs are not edited in place; record changes as a new ADR that
  supersedes the prior one and update its status line.
- **Enforcement first:** prefer a machine check (a contract test or typed contract) over a
  prose rule. The canonical enforcer for these boundaries is
  `tests/contract/test_architecture_invariants.py`.

---

## ADR-0013 — Centralized MAS: one orchestrator hub, two orchestration modes

**Status:** Accepted (PLAN-20260809-001 WP4b, 2026-09-27; text and contract accepted by the owner 2026-09-20). · **Amended by [ADR-0014](#adr-0014--one-loop-one-substrate-the-orchestrators-plan-is-the-assignment-stream) (2026-10-05)**

**Context.** PLAN-20260809-001 made the interaction-level trajectory Agent-driven, but it
did so by giving a *team member* (`TeamSpec.coordinator_id`) the assign/conclude authority.
The owner's review found that this creates a second hub below the session orchestrator and
duplicates the session-level coordination (plan → node → gate → revise_plan) on a second
substrate (`DurableInteraction`). A survey of production agent systems (Anthropic research
system and Managed Agents, LangChain Open Deep Research, Manus, OpenAI/Gemini Deep Research)
shows a single hub with leaf sub-agents as the dominant shape; classical MAS theory (Simon,
Horling & Lesser, Smith/Sandholm) records the per-level costs of nested hubs. Recursion, in
the only sense that matters for context isolation, is already what an autonomous
orchestrator does when it decomposes work into fresh sub-agent episodes.

**Decision.**
- **One hub.** The session orchestrator agent is the only planner and coordinator. It owns
  the DAG, every `assign`, every `conclude`, and every `revise_plan`.
- **Sub-agents are leaf executors.** A sub-agent runs in a fresh Harness episode, works
  inside its assignment (local reasoning and tool use), and returns a result to the
  orchestrator only. It does not plan for others, does not assign, does not create
  sub-agents, and does not end an interaction. Control rejects at admission any child
  effect that would make a sub-agent a hub.
- **Two orchestration modes, one mechanism.** *Declared*: the DAG and its recipes
  (TEAM/BROADCAST, TEAM/PIPELINE) are fixed by code or YAML; the
  orchestrator executes them and agents fill node content. *Autonomous*: the orchestrator
  produces the plan, including sub-agent specifications, assigns step by step, and revises
  after gate feedback. Both modes are admitted by the same Control rules and evaluated by
  the same pure protocol semantics in `hydramind.mas`; an `assign` may only name a
  sub-agent the admitted plan declares, and new sub-agents enter only through an admitted
  `revise_plan`.
- **Mode is declared, never inferred.** A node or team states its mode in the plan or YAML;
  Control records it and never derives it from the presence of a field or a caller label.
- **`TeamSpec.coordinator_id` is retired.** A team is a roster of sub-agents the orchestrator
  drives; TEAM/COORDINATOR as a member-led recipe is removed from the executed envelope.
  The decision fact (`DurableCoordinationDecision`), its atomic recording, decision-only
  admission, derived return edge and resume introduced by PLAN-001 WP2 are kept unchanged;
  their producer becomes the orchestrator's own episode.
- **Decentralized coordination is a later, separate decision** (DP-20260815-001 remains
  the guardrail). It changes where decisions originate, not the semantics layer or the
  ledger, both of which are designed to be reused.

**Consequences.**
- ADR-0007's "coordinator/delegation/debate modes" and ADR-0008's "who-acts-next in
  delegation/debate/coordinator modes" are read as: who-acts-next is the orchestrator's
  decision in autonomous mode and the declared order in declared mode.
- One coordination substrate: an orchestrator driving a roster *is* the interaction; the
  session node no longer nests a second hub.
- Vocabulary in architecture docs: "orchestrator" and "sub-agent". "Coordinator agent",
  "planner agent" and "recursion" are not used as design elements.
- Machine-guarded: `hydramind/mas` imports no layer; Control and Orchestration contain no
  protocol arithmetic, only calls into `mas.protocol_semantics`; a sub-agent spawning a
  sub-agent is rejected by an admission test.
- **VOTE as a mode left the executed envelope (PLAN-20260809-001 WP4c, 2026-09-27).** No
  centralized design ships voting as a coordination mode (research:
  `dev-notes/research/PLAN-20260809-001-vote-in-centralized-designs.md`); `CollaborationMode.VOTE`,
  `AggregationStrategy.VOTE` and `ArbitrationStrategy.MAJORITY` stay declared so they can be
  named and rejected, and every vote-only contract, Control recompute, tie branch, event and
  prompt advertisement was deleted. If ever needed, voting is an aggregation option of the
  declared BROADCAST recipe, undecided allowed, next step decided by the orchestrator.
- **Realized field names (WP4b).** `CollaborationProtocol.orchestration:
  Literal["declared", "autonomous"]` (default `declared` for user-declared recipes; a planner
  must state it, `planning_payloads._REQUIRED_PROTOCOL_FIELDS`); `autonomous` requires
  `mode=team`, `topology=broadcast`, `aggregation=coordinator_summary`, and
  `coordinator_summary` requires `autonomous`. `TeamSpec.coordinator_id` and
  `CollaborationTopology.COORDINATOR` are removed; `EXECUTED_MODE_TOPOLOGY_PAIRS` holds the
  declared pairs. The hub actor id is the reserved constant
  `hydramind.mas.ORCHESTRATOR_ACTOR_ID == "orchestrator"` (no roster member may claim it); its
  turns are child episodes under the node's role and instructions plus
  `builtin_prompts/orchestrator.py`, and `CoordinatorOutcome` carries the summary only. The leaf
  rule is `SessionService.admit_child_execution` (a child attempt id can never be the requesting
  parent). Control reads the mode from the admitted `mas_team` only; no durable label restates it.

---

## ADR-0014 — One loop, one substrate: the orchestrator's plan is the assignment stream

**Status:** Accepted (PLAN-20261002-001, 2026-10-05; direction confirmed by the owner 2026-10-04, text revised after multi-agent review). Amends ADR-0013 ("Two orchestration modes", "Mode is declared … a node or team states its mode", "Declared: the orchestrator executes them", the "kept unchanged" clause for the PLAN-001 WP2 decision fact, and the Consequences "One coordination substrate" and "Realized field names"), ADR-0007 (the amendment note that the scheduled unit stays the team interaction), ADR-0012 (spawn recorded via durable interaction + turn-lease) and the ADR-0008 addendum (hub-only return timing). Each decision states when it takes effect. **Amended by [ADR-0015](#adr-0015--gates-report-check-facts-control-routes-by-a-fixed-table-decisions-are-session-facts)**: the D5 sentences on integrity failure and REQUIRES_DECISION become route-table rows R1/R2. **Amended by [ADR-0016](#adr-0016--an-execution-failure-is-a-decision-point-not-a-legality-violation)**: D5 gains trigger (d), an execution failure in an autonomous session; D8 no longer places integrity in the Gate.

**Amended by [ADR-0018](#adr-0018--main-agent-behavior-and-harness-execution-boundary) (2026-10-24)**: D3(b)'s separate pre-M2 migration and the corresponding migration order are superseded; main harness integration is accepted with M2's unified main loop.

**Context.** After ADR-0013 two decision loops and two substrates remained: the session loop (plan once, pick the first ready node, node gate, revise only after a gate failure; RuntimeSession node attempts) and the in-node team loop (orchestrator turn assign/conclude; DurableInteraction). They coupled only through the parent node report, the orchestrator's plan/revise ran as a bare provider call with no decision fact, and a fixed REPLAN gate decision (`repair_decision_for_delta`) redid the failed node regardless of what the orchestrator proposed. ADR-0007's single-member interaction and ADR-0013's single coordination substrate were not yet realized.

**Decision.**
1. **One loop** (effective M2). In an autonomous session the orchestrator's plan is the assignment stream: a node is one assignment to one sub-agent, plan edges are ordering decisions the orchestrator already made, a revise is the next decision, and completion is an admitted `complete` mapped to the existing SessionTransitionProposal COMPLETE. An empty or no-change delta is not completion. Declared sessions keep mechanical completion: by default the admitted DAG sinks in blueprint order, or the explicit admitted `WorkflowBlueprint.result_nodes` on a root declared workflow.
2. **One substrate** (effective M3). Decision facts, readiness, return edges and resume live on session-level node attempts; each node execution is a single-member interaction (ADR-0007 fulfilled; multi-member team interactions retire). DurableInteraction (both branches) retires at M3, and not before named parity tests pass on the session path: decision-fact fields, zero-write refusal, decision-only admission, crash/resume, lease/recovery, and emitted event kinds including failed plan/revise.
3. **Decision facts and episodes.** (a) Effective M1: each plan/revise yields a session-level decision fact (actor, kind ∈ {plan, revise, no_change, complete}, round, trigger, PlanDelta digest, base/result workflow digest) written in the same Control write as the blueprint change or session transition; revise admission reads it. (b) Effective after WP2 and before M2: every agent decision turn (orchestrator plan/revise and any reviewer sub-agent) runs as an ExecutionHarness episode before any legacy path is deleted; the orchestrator receives only session-declared tools, none by default.
4. **Mode per session** (field effective M1, per-node retirement M2). The mode is an admitted session field `orchestration ∈ {declared, autonomous}` set from an explicit declaration; a missing or mismatched value is refused with zero writes; it is never derived from the entry point or a caller label. In a declared session Orchestration advances the admitted DAG as config and Control records; no agent makes routing decisions. Per-node `CollaborationProtocol.orchestration` retires at M2. Inside an autonomous plan a declared sub-DAG is the pure expansion of a user-declared recipe; the orchestrator only chooses whether and where to instantiate it. A revise MUST NOT add, remove, update or requeue any node inside it or change its internal edges; it MAY add edges into its entry nodes or out of its exit nodes and MAY cancel the whole sub-DAG as one unit. A PlanDelta violating this is refused with zero writes and consumes one decision round.
5. **When the orchestrator decides** (effective M1). Orchestration's loop re-invokes the orchestrator (mechanism; it never chooses the output) only when: (a) an autonomous session has no ready and no in-flight node; (b) a node's declared deterministic delivery check fails; (c) `decision_rounds_remaining <= k`, k admitted config. Integrity failure goes to FAILED via Control/Gate. REQUIRES_DECISION goes to AWAIT_GATE for a human. The order among independent ready nodes is mechanism; ordering that matters is an edge. The orchestrator controls its own granularity through the shape of its plan.
6. **Resolution of a failed node** (effective M1). On trigger (b) the orchestrator's output MUST carry a typed resolution for the failed node: `redo | replace | accept | fail_session`. Control applies exactly that resolution in the same atomic write as the decision fact and revision. Control never synthesizes REPLAN, requeue or `complete`. A missing or malformed resolution is refused with zero writes and consumes a round. Budget exhaustion goes to FAILED with a recorded reason, never AWAIT_GATE. A human decision (R2/R4) is a decision fact whose actor is the human; it consumes no decision round.
7. **Budget** (effective M1). A decision round is one admitted or refused orchestrator episode, counted durably by Control (reserved before invoke). `max_decision_rounds` is a required EffectiveExecutionProfile field for autonomous sessions and None for declared sessions; it replaces `max_auto_repairs`. No hardcoded default.
8. **Three rule classes.** Class I: user-declared recipe rules. Class II: system legality as in ADR-0007/0008 (harness boundary, sandbox, artifact root, schema, capability, queue/DLQ, admission legality). Class III: declared deterministic delivery checks. Quality is judged by agents, never by a content rule and never inside the Gate: an LLM artifact reviewer exists only as an MAS role — a sub-agent the orchestrator assigns (a review node whose output returns to the orchestrator) or the orchestrator itself at its decision points. The Gate holds integrity and declared deterministic checks only. A pass/fail never triggers retry or repair by itself — the orchestrator's resolution does. (Owner ruling 2026-10-05; the existing in-gate semantic verifier is removed by a dedicated work package.)

**Stop-rules.** Nodes enter the blueprint only via the initial plan or an admitted PlanDelta (autonomous) or the admitted workflow (declared). Control remains the only RuntimeSession mutator. The expanded sub-DAG digest equals that of the equivalent hand-written YAML, and the expander adds nothing not declared. No new trigger, rule class or decision kind without a new ADR.

**Consequences.** Upstream outputs inside a plan are consumed downstream without orchestrator review unless the orchestrator plans a checkpoint; this is the price of decision-time granularity. Vocabulary is orchestrator, sub-agent, node, plan; code names `planner` and the planner model route persist until M3. Migration order lives in PLAN-20261002-001: M0 → M1 → WP2 → node-level acceptance → M2 → M3. Not in scope: decentralized coordination, Debate, recursion, Vote.

---

## ADR-0015 — Gates report check facts; Control routes by a fixed table; decisions are session facts

**Status:** Accepted (PLAN-20261002-001 G0, 2026-10-07; principles and text approved by the owner 2026-10-07). Amends ADR-0004 (Decision, second and third sentences), ADR-0008 (the Decision "gating layer" item and the first Consequences item) and ADR-0014 (D5, third and fourth sentences); see Amends. Each decision states when it takes effect. **Amended by [ADR-0016](#adr-0016--an-execution-failure-is-a-decision-point-not-a-legality-violation)**: D1 holds no execution-integrity check; D2 gains row R5a and its last sentence is replaced.

**Context.**
- The gate currently carries both checking and deciding: among the five `GateVerdict` values `REQUIRES_DECISION` says *who acts next*, `GateContract.severity` decides whether a check may BLOCK, `HumanInLoopEvaluator` expresses human approval as a gate, `TimeoutEvaluator` expresses a runtime timeout as a gate, and `SemanticArtifactVerifierRunner` makes an LLM judgment required gate evidence. An evaluator exception becomes NOT_PROVEN (`gating/base.py:308`), so a runtime error is swallowed into a check conclusion. M1 can only infer "a delivery check failed" from a whitelist of verifier profiles (`session_decisions.delivery_check_failed`).
- External survey (PLAN-20261002-001 gate-vs-decision survey, §2): human approval as its own layer is the consensus of every surveyed framework; "checks only report, routing lives elsewhere" is done strictly only by Temporal and LangGraph core, which are exactly the durable, auditable, single-writer systems; checks that trigger repair directly exist only in CrewAI (already rejected by ADR-0014 D8); putting LLM review in the check step is the majority practice (CrewAI, OpenAI, ADK, LangChain); a human overriding a failed check has essentially no precedent; Claude/CrewAI/ADK let checks rewrite results, which breaks the evidence chain.
- The owner ruled on 2026-10-05 that LLM review can only be an MAS role, and on 2026-10-07 approved the three-layer split, the route table, the extension rule and the error principle (PLAN-20261002-001 §6 ①–⑥).

**Decision.**
1. **Gates report check facts only** (effective G1). Each check yields one fact: category ∈ {legality, delivery}; status ∈ {passed, failed, unverifiable}; a `reason_code`; and evidence references bound to this execution and contract. The gate's overall conclusion is only authorize / not authorize: it authorizes the original proposal only when every fact passed. A gate never expresses who acts next, whether to retry, or a severity, and never rewrites an execution result or report.
2. **Control routes by a fixed table** (effective G1; rows are added only by ADR). Rows are evaluated top-down; the first match wins:

   | # | Condition | Route | Allowed dispositions |
   |---|---|---|---|
   | R1 | any legality check failed | node and session FAILED | none; not overridable (by a human or the orchestrator) |
   | R2 | any check unverifiable | node suspended for a human | redo / fail only; the orchestrator is not involved |
   | R3 | any delivery check failed (autonomous session) | the orchestrator (ADR-0014 D5(b), implemented in M1) | redo / replace / accept / fail_session |
   | R4 | any delivery check failed (declared session) | node suspended for a human (recipe-defined dispositions deferred to M2) | redo / fail / accept |
   | R5 | all passed | execute the original proposal | — |

   An accept must name the failed checks it accepts (by check-fact identity), and this is recorded in the decision fact; only delivery failures can be accepted, never a legality failure or an unverifiable result. A timeout is a runtime fact (WP2) that Control routes by this table; it is not a gate check.
3. **Decisions are session-level facts** (effective G2). Human and orchestrator decisions become one kind of session-level decision fact (the actor may be a human); `GateDecision` / `Gate.decision` retire and the authorization source changes from GATE_DECISION to DECISION. Control provides one submission entry that limits the allowed dispositions by the route row the stop belongs to; after a decision is written the session is re-enqueued. No new FSM state is added.
4. **HITL is a declared decision point** (positioning effective G1, submission entry G2). "A human decides here" is declared by the recipe or plan, not by a gate evaluator; the entry through which a human submits a decision, and re-enqueueing after it, are implemented in G2.
5. **Extension rule.** A gate can be extended in only two ways: a new deterministic check (which only emits facts), or a new row in the route table (which needs a new ADR). Anything that needs judgment goes to an MAS role (a reviewer sub-agent assigned by the orchestrator, or the orchestrator itself) or to a declared human decision point. An LLM judgment (including a safe/unsafe judgment) may enter the route table only as an evidence-bound fact; the gate checks only that the evidence exists and is bound to this execution and contract, and never uses the judgment's content as an authorization condition.
6. **Error principle.** A rule constraint is never implemented as a forced error (an unmet rule is a fact plus a route, not an exception); a runtime error is always raised, never swallowed or rewritten into a check conclusion.
7. **LLM review never enters the gate** (a deliberate divergence from most frameworks). In an MAS, review is budgeted, auditable, redoable agent work and exists as a role; placing it inside the gate would let judgment pose as mechanism and bypass the budget and the decision facts.

**Consequences.**
- Gate output is decoupled from routing: adding a check never changes a route, and a route changes only by changing the table (by ADR). M1's profile whitelist is replaced by "delivery category + failed status".
- Removed: `GateVerdict.REQUIRES_DECISION`, `GateContract.severity` / `GateSeverity`, `GateContract.timeout_seconds`, `HumanInLoopEvaluator`, `TimeoutEvaluator`, `SemanticArtifactVerifierRunner` and the `artifact.semantic.*` evidence; `SchemaCheckEvaluator` reports delivery facts only. A task contract that declares a semantic rubric is refused at admission (handled like numeric thresholds, never silently dropped).
- Review capability stays in the MAS layer: the orchestrator can plan review nodes; a declarative "must be reviewed" recipe expression is deferred to WP2/M2.
- An evaluator exception fails the current gate evaluation and propagates; the runtime handles it as a runtime error (queue nack / retry). There is no longer an `evaluator_error` NOT_PROVEN.
- Between G1 and G2, declarative human approval is unavailable (`HumanInLoopEvaluator` is removed and the HITL entry is not yet built); human decisions for R2/R4 keep using the existing `GateDecision` path. **Landed in G2:** `GateDecision` retired; human and orchestrator decisions are `DecisionFact`s submitted through one row x actor table (`ControlPlane.submit_decision`, `hydramind decision list|submit`). A recipe- or plan-declared human decision point (D4) is split out to G3.
- **Known limitation (until G2):** in queue mode, once a node enters AWAIT_GATE its message has already been acknowledged unconditionally (`runtime_worker.py:184`), so a submitted decision is not re-enqueued; a human decision can only be resumed manually in the same process. **Landed in G2:** the AWAIT_GATE ACK stays; the CLI/runtime layer re-enqueues the session after a decision, and a worker re-entering a waiting session reports its durable stop instead of raising.

**Amends.**
- **ADR-0004**, two sentences of the Decision are superseded:
  - "Quality gates, policy gates, HITL gates, timeout gates, and verifier results are all expressed this way." → A gate expresses only deterministic checks (legality, delivery), presented as check facts; HITL is a declared decision point, a timeout is a runtime fact, and LLM review is an MAS role (ADR-0015 D1/D4/D7).
  - "state transitions and repair/replan decisions are *authorized by* gate results, not by ad-hoc inline checks." → A state transition is authorized or not authorized by the gate; where a non-authorized result goes is decided by Control's fixed route table; repair/replan is decided by orchestrator or human decision facts, never by a gate result (ADR-0015 D2/D3).
  - Context, Consequences and the remaining Decision sentences are unchanged.
- **ADR-0008**:
  - Decision "gating layer → safety/boundary authorization (`GateResult`)" → "gating layer → check facts and authorize / not authorize (`GateResult`); where a non-authorized result goes is decided by Control's fixed route table".
  - Consequences "ADR-0004 gates continue as **safety/governance authorization**, not a decision engine." → append "A gate does not express routing either; routing is Control's fixed table (ADR-0015)."
- **ADR-0014 D5**, third and fourth sentences "Integrity failure goes to FAILED via Control/Gate. REQUIRES_DECISION goes to AWAIT_GATE for a human." → "A failed legality check goes to FAILED (Control route table R1). An unverifiable check (NOT_PROVEN) suspends the node for a human decision (R2, redo/fail only)." The rest of D5, D6 and D8 are unchanged (D8 already agrees with this ADR).

---

## ADR-0016 — An execution failure is a decision point, not a legality violation

**Status:** Accepted (PLAN-20261002-001 WP2a, 2026-10-22; accepted by the owner 2026-10-22). Amends ADR-0014 (D5, D8) and ADR-0015 (D1, D2); see Amends. Effective with WP2a.

**Context.**
- The gate's always-on execution-integrity evaluator read the episode's failure category and `report.error` and reported an execution failure as a failed legality check. Route R1 then failed the node and the session; no decider took part.
- Binding legality (session, node, this execution, current attempt, lease, evidence references) is checked by episode admission (`episode_admission.validate_episode_outcome`) before any gate runs. An unbound outcome is refused with zero writes and handled as a runtime error; it never reached R1.
- A FAILED node is terminal in the node FSM and the orchestrator's typed resolutions apply only to stops, while `_commit_failed_execution` failed the session unconditionally. One failed node in an autonomous session therefore failed the session.
- After WP2a, reaching a turn limit ends the loop and hands back the result, and runtime errors abort and propagate. The remaining execution failures are the ones a harness reports explicitly, including an unauthorized child turn.

**Decision.**
1. **Integrity is not a gate check.** Binding legality is guaranteed by episode admission and carried into the `GateResult` by `EpisodeGateSubject`. The gate never reads an execution's failure category or `report.error`. The execution-integrity evaluator and its contract ref retire; the registry's own structural unverifiable facts are labelled by `hydramind.gate.policy`. R1 is reached only by a declared legality check.
2. **An execution failure is a decision point (autonomous).** A new route row, between R4 and R5:

   | # | Condition | Route | Allowed dispositions |
   |---|---|---|---|
   | R5a | the gate authorized a FAIL proposal (an execution failure the harness reported), autonomous session | node suspended for the orchestrator (the existing PENDING_GATE / WAITING_GATE stop) | redo / replace / fail_session |

   Accept is not allowed: there is no delivery to accept, and ADR-0014 D6 binds accept to a COMPLETE proposal. The node is FAILED only when the orchestrator chooses fail_session. A human does not take part.
3. **Declared sessions keep the recipe rule.** An authorized FAIL proposal executes as R5: the node and the session are FAILED. This is a Class I recipe rule, not a gate judgment.
4. **An unauthorized child turn** (a TEAM member step that did not pass its checks) is an execution failure of its node and follows Decisions 2 and 3; it no longer borrows `FailureCategory.UNKNOWN`.

**Consequences.**
- No new FSM state, state transition, decision kind or `FailureCategory` value; the existing stop and typed resolutions are reused. The trigger value `execution_failed` names D5(d); Orchestration maps it from the route row Control reports and never recomputes the route.
- An R5a decision takes one decision round; exhausting the budget goes to FAILED as in ADR-0014 D6. A resolution whose trigger does not answer its stop's row is refused with zero writes.
- `_commit_failed_execution` fails the session only for R1, a declared R5 FAIL, and a fail_session decision.
- Retiring the integrity contract ref changes the built-in gate profile digests; persisted policies carry the new digests.

**Amends.**
- **ADR-0014 D5**: append trigger "(d) a node in an autonomous session reports an execution failure (R5a)"; the sentence "Integrity failure goes to FAILED via Control/Gate" (already amended by ADR-0015) reads "A legality failure (R1) goes to FAILED".
- **ADR-0014 D8**: "The Gate holds integrity and declared deterministic checks only." → "The Gate holds declared deterministic checks only; binding integrity is admission legality."
- **ADR-0015 D1**: the gate holds no execution-integrity check (Decision 1 above).
- **ADR-0015 D2**: the table gains row R5a. The last sentence "A timeout is a runtime fact (WP2) that Control routes by this table; it is not a gate check." → "Reaching an iteration's turn limit ends the loop and hands back its result (WP2a); it is neither a gate check nor a route."

---

## ADR-0017 — One built-in execution harness; ReAct is loop capability

**Status:** Accepted (PLAN-20261002-001 WP2c, 2026-10-24; direction confirmed by
the owner). Amends ADR-0011 and ADR-0012; see Amends. Effective with WP2c.
**Amended by [ADR-0018](#adr-0018--main-agent-behavior-and-harness-execution-boundary) (2026-10-24)**: the standalone WP2d consequence is superseded; the single built-in implementation and injection boundary remain.

**Context.** ADR-0011 used a second built-in harness to prove replaceability, and
ADR-0012 recorded its explicit-submit rename. The owner reviewed that split and
determined that ReAct is a common general agent loop, not a reason to maintain a
second execution harness. Separately, the policy objects retained after the
PLAN-20260623-001 trim still had no production consumer except the retired
implementation's turn override; keeping them advertised constraints and recovery
knobs that the default path did not enforce.

**Decision.**
1. **One built-in implementation.** `HydraMindExecutionHarness` is the sole
   built-in `ExecutionHarness`. `ExplicitSubmitExecutionHarness` and its module
   are deleted, with no `done`/`submit` replacement and no compatibility alias.
   The ordinary ReAct-style model → tool → observation cycle remains part of the
   default multi-round loop; it is not a second harness identity.
2. **The injection boundary remains.** Keep the `ExecutionHarness` protocol,
   typed episode request/outcome, and `execution_harness_factory`. External
   implementations and test doubles may still be injected while provider, tools,
   Control, gates, and orchestration remain fixed. Live acceptance is narrower by
   design: it accepts only the exact default built-in type and remains fail closed
   on missing provider-to-episode/evaluator provenance.
3. **Retire the empty policy surface.** Delete `ExecutionHarnessPolicy`,
   `ExecutionConstraints`, `RecoveryPolicy`, `SubagentPolicy`, their exports, and
   `ExecutionEpisodeRequest.policy`. The tool-turn budget comes only from the
   admitted, constructor-injected `max_tool_rounds`; no request policy overrides
   it. `FailureCategory` and `RecoverySignal` are unchanged because their separate
   question is undecided.
4. **Default behavior is unchanged.** Preserve multi-round tools, TEAM/subagent
   execution, Control/Gate routing, normal max-turn completion with unexecuted
   calls recorded, and runtime-error abort/propagation. Deleting the second
   implementation must not delete default-path coverage or the factory tests.

**Consequences.**
- Production contains one built-in implementation and no empty policy types;
  architecture guards reject their return and pin the absent request field.
- Native-team replay continues to produce and reproduce verifiable artifacts on
  the default path. Factory injection remains covered by test doubles.
- WP2d decision episodes are accepted only against the default built-in harness;
  dual-harness equivalence is no longer a requirement.
- Historical ADR and synthesis tables may retain the former second implementation
  only with explicit historical scope; current architecture and operator docs
  describe one built-in implementation plus the external injection boundary.

**Amends.**
- **ADR-0011**: the active two-implementation bullet and any current requirement
  for an N4-style second built-in proof are superseded. Provider/harness
  separation, protocol replaceability, replay taxonomy, and live acceptance
  identity requirements remain.
- **ADR-0012**: the alternate-harness rename note and the Phase-2 residual that
  retained self-contained empty policy knobs are historical and superseded. The
  narrow data-plane stance and orchestration-owned spawn act are unchanged.

---

## ADR-0018 — Main Agent behavior and harness execution boundary

**Status:** Accepted (PLAN-20261002-001 architecture correction, 2026-10-24;
the owner rejected a separate planning/replanning execution entry and requested
research-led correction). This records the responsibility boundary and revised
migration dependency; it does not mark the runtime migration complete.
The responsibility ruling is the owner's; the staging below is the resulting
research-backed design correction, not a claim of line-by-line owner approval
or authorization to implement all of M2/M3 in one change.
Amends ADR-0012's configuration reconciliation, ADR-0014 D3(b) and migration
order, and ADR-0017's standalone WP2d consequence.

**Context.** At `fc3cf1b`, the session main uses `ModelGoalPlanner` and
`PlannerJsonInvoker` to call the provider. An autonomous TEAM node constructs another
`orchestrator` with its own interaction context and executes its coordination
turns through the harness. The shared actor label does not unify these contexts.
The current harness request requires a session and node execution, while the
initial main decision precedes session creation. The withdrawn WP2d proposal
added `run_decision_episode` to accommodate that mismatch, leaving the split
main responsibilities intact. Its review checked interface consistency without
checking this architectural premise.

**Decision.**
1. **Main Agent owns business decisions.** Planning, delegation, interpreting
   member feedback, replanning, and completion are behaviors of the main Agent.
   The harness supplies its execution conditions and controls, including the
   model/tool loop, permitted context and tools, execution limits, and evidence.
   Do not add a separate execution entry for planning or replanning. Merely
   renaming the withdrawn wrapper does not satisfy this decision.
2. **Configuration is not decision authority.** In ADR-0012, member/tools/
   instructions configuration means the declared or admitted input supplied to
   execution. It does not let the harness choose the next member, redo work, or
   finish the task as business policy. Orchestration performs spawn and advances
   declared recipes or admitted assignments; Control alone commits durable
   state; gates report deterministic check facts and authorization.
3. **Unify the acceptance boundary.** Replace ADR-0014 D3(b)'s separate
   before-M2 delivery with main harness integration as part of M2's main-loop
   unification. Main and members must use the selected harness's general Agent
   execution capability, with node-specific report/commit binding kept separate
   from that capability. No fabricated session/node and no second decision
   harness. Implementation may proceed in stages, but removing a provider
   bypass alone does not complete the migration. The main's tools remain only
   those explicitly declared for the session, none by default.
4. **Prove the Agent trajectory.** One main must take a goal, propose
   assignments, receive authoritative member feedback, and make the next
   permitted revision, resolution, or completion decision. The autonomous
   node-scope hub retires under M2. Context must be reconstructible from
   authoritative facts; this does not require one persistent Python object,
   unbounded conversation history, or a model call after every member return.
   Harness replacement must cover both main and member execution. These
   behavioral checks supplement injection and architecture checks.
5. **Preserve migration dependencies and existing behavior.** Node-level
   acceptance remains a prerequisite for M2 coordination migration; declared
   recipe expansion/protection, session mode, and decision accounting remain
   part of that work. M3 substrate retirement still requires every ADR-0014 D2
   parity condition. This correction changes no D5 trigger, Control route,
   decision kind, model route/parameter, default tool permission, or budget.
   WP2b's single-call main decision and strict refusal remain until an explicit
   change defines any tool-interaction accounting. No hidden repair or retry.

**Consequences.** WP2a/b/c remain completed. WP2d is withdrawn as an independent
interface delivery; its execution-boundary objective is tracked within M2.
The current provider bypass and separate TEAM context remain migration gaps,
not endorsed alternative architecture. The sole built-in harness, external
injection seam, live-acceptance identity rules, Control ownership, gate routing,
leaf-member rule, and deferred decentralized/recursive scope remain intact.
No runtime code changes are claimed by this ADR.

**Research basis.**
- [Anthropic's multi-agent research system](https://www.anthropic.com/research/multi-agent-research-system)
  describes a lead Agent that plans, delegates, and uses returned findings.
- [Anthropic Managed Agents](https://www.anthropic.com/research/managed-agents)
  separates the model/tool harness, session history, and execution environment.
- [Deep Agents architecture](https://github.com/langchain-ai/deepagents/blob/main/libs/ARCHITECTURE.md)
  distinguishes the Agent loop, harness configuration, and durable runtime.

These support the division of responsibilities, not a transfer of their state
ownership or scheduling choices into HydraMind. Reviewed 2026-10-24; the
Deep Agents link is a moving branch, not a pinned implementation dependency.
