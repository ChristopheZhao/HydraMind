# HydraMind Architecture — Overview

> Four-layer harness MAS framework. This document is the index; deep designs live in `10-…`, `20-…`, etc.

> Current note (2026-10-24): provider/model access and the replaceable execution
> shell are distinct. `ModelProvider` owns provider calls and routing;
> `ExecutionHarness` owns the agent execution episode. HydraMind ships only
> `HydraMindExecutionHarness`; the protocol and factory retain the external
> injection boundary (ADR-0017). The retired `HarnessBackend` page is historical
> only; see [`10-execution-harness.md`](10-execution-harness.md) and ADR-0011.

## 1. Design Stance

HydraMind takes four positions that distinguish it from existing MAS frameworks (LangGraph, AutoGen, CrewAI, Letta, Google ADK):

1. **Harness ≠ Framework, and provider ≠ harness.** The MAS framework orchestrates **on top of** a replaceable agent execution shell (context/memory behavior, tool loop, trace/evidence, recovery, subagent strategy). That shell is `ExecutionHarness`, and it is distinct from *model/provider selection* (`LLMProvider`/`ModelProvider`). Provider switching proves routing flexibility; the factory boundary permits an external `ExecutionHarness` while holding provider, tools, control, gates, and orchestration fixed. The sole built-in implementation is `HydraMindExecutionHarness`; ReAct is a capability of its general model/tool loop, not a reason for another built-in shell (ADR-0017). External Agent SDK adapters (Claude SDK, OpenAI Agents SDK) are not a near-term core direction.
2. **Goal-driven, workflow-compatible.** The primary user input is a `GoalSpec`, which a planner turns into an `ExecutionPlan`. YAML workflows remain useful recipes and test fixtures, but they are no longer the conceptual source of planning truth.
3. **Agent–Queue Decoupling.** Runtime state is a typed SoT (`RuntimeSession`) owned by the control layer. The queue (`QueueAdapter`) only handles eligibility scheduling — no business logic, no orchestration state in the worker pool.
4. **Gating as a First-Class Contract; decisions stay with agents and humans.** Gates run deterministic legality and delivery checks and emit typed check facts (category, passed/failed/unverifiable, reason code, bound evidence) plus one authorize/not-authorize conclusion. They are not optional callbacks bolted onto a workflow, and they never route or decide: Control routes a non-authorized result by a fixed table (ADR-0015), and repair/replan/accept are decision facts produced by the orchestrator or a human. HITL is a declared decision point, timeouts are runtime facts, and LLM review is an MAS role — none of them is a gate.

## 2. Four-Layer Harness Architecture

```
Governance      ─ contracts, replay/eval evidence, audit, closeout criteria
Orchestration   ─ goal planning, task topology, subagent coordination, harness/tool loop driving
Control         ─ narrow execution control + RuntimeSession SoT mutation
Gating          ─ GateEvaluator + GateResult + GateContract
Runtime         ─ queue/worker/session-store mechanics, never semantic SoT ownership
Harness         ─ ExecutionHarness: replaceable execution episode shell
Provider        ─ ModelProvider: provider/model routing and model calls
```

The **four semantic layers** — Governance, Orchestration, Control, Gating — are
what "four-layer" names: they hold the reasoning, state ownership, and policy.
They run on the replaceable **Harness** substrate and lean on the **Runtime**
mechanics row, neither of which owns semantic state. Native MAS protocol
semantics (who is enabled next, what a turn answers, when an interaction is
complete, which committed messages the typed outcome reads) are the pure
functions of `hydramind.mas.protocol_semantics`: Orchestration proposes with
them and Control re-checks the same functions over the same admitted facts
(ADR-0013, Centralized MAS). There is no separate "kernel" layer.

**Single-ownership rules** (avoid the dual-mainline bug we saw in the reference project):

| Surface | Owner | Notes |
|---|---|---|
| Runtime state mutation | Control layer (`SessionService`) | Orchestrator/planner decide, Control writes |
| Model invocation | Provider layer (`ModelProvider`) | Orchestration & Control never `import anthropic` |
| Agent execution episode | Harness layer (`ExecutionHarness`) | Multi-turn loop, tools, trace/evidence, recovery strategy |
| Workflow eligibility | Queue layer (read-only on SoT) | Queue may check, never mutate |
| Check facts and authorization | Gating layer | Emits facts + authorize/not-authorize; Control routes by a fixed table (ADR-0015) |
| Protocol semantics | `hydramind.mas` (pure) | Enablement, reply edge, completion, outcome source; imports no layer, holds no state; Orchestration and Control only call it |
| Detailed trajectory | Observability/Governance | Runtime and orchestration emit events; trace is evidence, not SoT |
| Episodic summaries | Memory projector | Derived from trace; stores summaries plus `trace_id` / `execution_id` references |
| Lifecycle of plans | Governance (SDD plan index via `sdd-plan-maintainer`, kept in maintainers' internal dev-notes) | Out of runtime; managed by skill |

**Vocabulary (ADR-0013).** The **orchestrator** is the session's single hub: it
owns the plan, every `assign`/`conclude` and every `revise_plan`, in two
orchestration modes — *declared* (the recipe is fixed by code or YAML) and
*autonomous* (the orchestrator's own turns decide). **Sub-agents** are leaf
executors: fresh episode, local tool use, result back to the orchestrator only.
**Mechanism vs. policy** (the Hydra/L4 reading): a mechanism computes
admissibility and never chooses — `mas.protocol_semantics`, Control admission,
Gates; the policy is the choosing party and is always an Agent. This is the
opposite of XACML's usage, where "policy" names the rule text.

## 3. Cross-Cutting Subsystems

- **Memory** (`hydramind.memory`) — Layered: short-term working memory plus long-term episodic snapshots. Episodic memory is a trace-derived summary store, not raw trajectory SoT.
- **Observability** (`hydramind.observability`) — Standard event types, trace correlation fields, JSONL/list/log/OTel observers, redaction helpers, and trajectory evidence for model/tool/control events.
- **Governance** (`hydramind.governance`) — Release evidence, replay package, and evaluation result contracts for audit/release workflows. Contract layer only; no P0 auto-evaluation engine.
- **Production runtime** (`hydramind.runtime`, `hydramind.runtime_worker`) — Goal/workflow helpers, queued goal sessions, SQLite `RuntimeSession` store, queue execution host, and doctor commands.
- **Configuration** — `GoalSpec`/`ExecutionPlan` for primary runtime input, YAML for reusable workflow recipes, environment for secrets. Prompts and schemas are config, not code.

## 4. Public API Surface

HydraMind keeps the package root intentionally small: `hydramind.__version__`
is the only root export. Framework users import stable alpha contracts from
the layer namespaces:

| Namespace | Public role |
|---|---|
| `hydramind.mas` | Native MAS contracts (`AgentSpec`, `TeamSpec`, collaboration protocol, workspace) |
| `hydramind.control` | `RuntimeSession` data contracts, `SessionService`, `ControlPlane`, apply intents, state enums |
| `hydramind.gating` | Gate contracts, registry, and built-in gate evaluators |
| `hydramind.orchestration` | Goal/workflow planning, orchestration agents, verifiers, memory-context contracts; the internal execution module holds the `ExecutionHarness` protocol and single built-in implementation |
| `hydramind.queue` | Session-id-only queue protocol and built-in adapters |
| `hydramind.runtime` / `hydramind.runtime_worker` | Runtime assembly helpers, queued-session helpers, worker result/liveness contracts |
| `hydramind.harness` | `LLMProvider`/`ModelProvider`, provider routing, and vendor-agnostic model wire types |
| `hydramind.tools` | Tool registry, policy, execution environment, and built-in tool registration |
| `hydramind.memory` / `hydramind.observability` | Memory stores/projectors and typed event observers |
| `hydramind.governance` | Release/replay/evaluation evidence contracts |

Each public namespace carries an explicit `__all__` snapshot enforced by
contract tests. Internal helpers, legacy collaboration projections such as raw
`subagent_group`, transport-specific implementation details, and prompt
rendering internals are not root-level public API.

## 5. Heritage & Diff vs Reference Project

HydraMind distills the four-layer architecture from a production-aged short-video-generation MAS that has been iterated for ~6 months. The heritage maps as:

| Reference module | HydraMind module | Generalization |
|---|---|---|
| `backend/app/services/runtime_session_service.py` | `hydramind.control.session` | Drop video-specific fields, keep state machine + SoT semantics |
| `backend/app/services/orchestration_control_plane.py` | `hydramind.control.plane` | Same; gate/apply loop is generic |
| `backend/app/services/audio_delivery_gate_evaluator.py` | `hydramind.gating.evaluators.example` | Become reference impl of `GateEvaluator` |
| `backend/app/agents/orchestrator.py` | `hydramind.orchestration.agent` | Generic `OrchestratorAgent`; prompts externalized |
| `backend/app/agents/memory/**` | `hydramind.memory.**` | Direct migration; interfaces already clean |
| `backend/app/task_queue.py` + `celery_app.py` | `hydramind.queue.*` | Behind `QueueAdapter` interface |

Known abstraction debts from the reference project (`mas_architecture_deviation_inventory_20260323.md`) are addressed by:
- Single-mainline design (orchestrator owns, control serves) — no dual `episode_orchestrator.py` parallel path.
- Prompt/schema externalized from day one.
- `ModelProvider` plus the harness package boundary prevent the `import anthropic` leak that the reference project had to refactor away; `ExecutionHarness` remains vendor-SDK-free.

## 6. Subsequent Documents

| Doc | Status |
|---|---|
| `10-harness-backend.md` | Historical tombstone · superseded by `10-execution-harness.md` |
| `10-execution-harness.md` | Current provider/harness split and replaceability contract |
| `20-control-plane.md` | Landed (P0-S2) |
| `30-gating.md` | Landed (P0-S3) |
| `40-orchestration.md` | Landed (P0-S4) |
| `50-memory-and-observability.md` | Landed (P0-S5) |
| `60-queue-adapter.md` | Landed (P0-S6) |
| `70-production-runtime.md` | Landed (P0-S7) |
| `80-governance.md` | Landed (P0-S9) |
| `90-decisions.md` (ADR log) | Landed (P0-S9) |
| `95-execution-harness-correction.md` | Corrective anchor (2026-06-18) |

## 7. Non-Goals (P0)

- Framework-core Web UI / Dashboard. External examples may render trace artifacts for operator/demo inspection.
- Auto-evaluation engine or replay service (P3+ if at all; P0 ships typed governance contracts only)
- Built-in vector stores / RAG layer (use external; only memory abstractions ship)
