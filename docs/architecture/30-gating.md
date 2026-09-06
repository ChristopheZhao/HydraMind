# 30 — Gating as a First-Class Contract

> Differentiation Anchor #2. In most MAS frameworks, "checkpoints" are callback hooks bolted onto a workflow. In HydraMind, gates are typed contracts evaluated by named evaluators, and they are the only authorized way to advance the state machine through a checkpoint.

## 1. Why Gating Deserves Its Own Layer

The reference project (short-video-maker) encoded gate authority as a hard-coded dict:

```python
_GATE_AUTHORITY = {
    "workflow_video_audio_delivery": {(AgentType.VIDEO_GENERATOR, "scene_video_completed")},
    ...
}
```

This conflated three orthogonal concerns:
1. **Which gate** can fire here (registration)
2. **What it checks** (evaluation logic)
3. **Who is authorized to trigger it** (policy)

HydraMind separates them:

| Concern | HydraMind primitive |
|---|---|
| Registration | `GateRegistry` |
| Evaluation | `GateEvaluator` Protocol |
| Trigger authority | persisted `NodeGatePolicy` + immutable `GateProfile` |
| Applicability | `GateContract.triggers` + `applies_to_nodes` |
| Outcome | proposal-bound immutable `GateResult` |
| Transition decision | stable external `GateDecisionInput`, bound by Control |
| Task evidence | `VerifierResult` / `FeedbackRecord` on `AgentReport` |

The control plane accepts a single `GateFn`. Gating provides
`GateRegistry.to_gate_fn()` that composes an immutable evaluator profile into
that function. The persisted node policy must match the profile before a
proposal can be authorized; a missing or mismatched policy fails closed.

## 2. GateContract — the typed declaration

```python
class GateSeverity(StrEnum):
    ADVISORY    # outcome PASS or REQUIRES_DECISION; BLOCK is not allowed
    BLOCKING    # outcome can be BLOCK; failure terminates the session

class GateContract(BaseModel):
    ref: str
    version: str = "1"
    description: str = ""
    triggers: tuple[str, ...] = ()         # boundary_event names that fire this gate
    applies_to_nodes: tuple[str, ...] = () # empty = all nodes
    severity: GateSeverity = GateSeverity.ADVISORY
    timeout_seconds: float | None = None   # for TimeoutEvaluator-style logic
```

A `GateContract` is data: it can live in YAML/JSON, be versioned, be linted in
CI, and be quoted in audit logs. An evaluator is the code that consumes a
contract and produces a `GateEvaluatorResult`.

## 3. GateEvaluator — the runnable evaluator

```python
class GateEvaluator(Protocol):
    name: str
    contract: GateContract

    async def evaluate(
        self,
        session: RuntimeSession,
        node: NodeState,
        outcome: ExecutionEpisodeOutcome,
    ) -> GateEvaluatorResult | None:
        """Return one side-effect-free result when the contract applies."""
```

The registry determines applicability before invoking an evaluator. An
applicable evaluator must return a typed result; `None`, an exception, contract
identity drift, or an unknown evidence reference becomes `NOT_PROVEN`.

Evaluators should prefer typed `VerifierResult` / `FeedbackRecord` evidence
when they need to explain task delivery status or repair guidance. A `GateResult`
answers whether the state machine may advance; verifier feedback answers why a
task is or is not acceptable.

`GateRegistry.to_gate_fn` retains every applicable evaluator result and applies
**halt-wins** aggregation:

- `BLOCK` (only allowed from `BLOCKING`-severity evaluators) → highest priority.
- `REQUIRES_DECISION` → halt pending an external decision.
- `NOT_PROVEN` → halt because the required proof is absent or inconsistent.
- `PASS` → authorize only when no evaluator halts the run.
- `NO_GATE_REQUIRED` → authorize only when the exact persisted built-in no-gate
  policy is present.

This means a "schema OK" evaluator does not preempt a downstream "human review
required" evaluator. Order still matters only among evaluators that produce the
same outcome class.

## 4. Built-in Evaluators (P0)

| Evaluator | Purpose |
|---|---|
| `SchemaCheckEvaluator` | Validate `AgentReport.output` against a Pydantic model; PASS or REQUIRES_DECISION on schema violation |
| `TimeoutEvaluator` | If the latest attempt has been RUNNING longer than `contract.timeout_seconds`, return REQUIRES_DECISION |
| `HumanInLoopEvaluator` | Always returns REQUIRES_DECISION — the explicit "wait for human review" gate |
| `VerifierFeedbackEvaluator` | Requires exact, provenance-bearing typed `VerifierResult` coverage and fails closed when proof is missing, degraded, or inconsistent |

Verifier evidence should be produced before the control decision, not inside the
gate. `TaskContractVerifierRunner` is the first deterministic runner: it checks
`TaskContract.expected_artifacts` under the run artifact root, emits
provenance-bearing `VerifierResult` / `FeedbackRecord` evidence, and leaves state
mutation to `ControlPlane` + `SessionService`. The gate remains the authorization
surface that decides whether failed verifier feedback pauses the session.

Shared Control workflow admission rejects mandatory TaskContract obligations
without an implemented, contract-activated proof producer. Current proof covers
expected artifacts (artifact.exists), declared-artifact local asset containment,
and enabled, uniquely named Agent semantic rubric checks. Numeric/content thresholds,
TaskContract acceptance_criteria/negative_cases, and unknown or inactive verifier_refs
fail closed; they are not dropped or silently converted into rubrics. Explicit refs
must name proof activated by this contract, not internal degraded/provenance summaries.
The configured execution entry must also supply the corresponding actual runner.

Admission and Gate coverage share the same required-proof derivation. A capability
declaration is not evidence: exact coverage, duplicate rejection, profile, provenance,
typed proof and semantic invocation checks remain unchanged. A disabled/empty quality
container with no active obligation invents no proof requirement, but explicit REQUIRED
gate policy is never downgraded and real obligations still forbid NO_GATE_REQUIRED.

`GoalSpec.required_tools` is temporarily unsupported. Goal workflow admission
rejects a non-empty declaration until a typed required-effect verification
contract exists. Required-tool completion is not inferred from planner output,
free-form dictionaries, or reconstructed inside `VerifierFeedbackEvaluator`.

User code adds custom evaluators by implementing the Protocol.

## 5. Composition with Control Plane

```python
from hydramind.control import ControlPlane, GatePolicyMode, NodeGatePolicy
from hydramind.gating import (
    GateContract,
    GateRegistry,
    HumanInLoopEvaluator,
    SchemaCheckEvaluator,
)

registry = GateRegistry(
    (
        SchemaCheckEvaluator(...),
        HumanInLoopEvaluator(
            contract=GateContract(ref="final_review", applies_to_nodes=("publish",))
        ),
    ),
    profile_ref="product.publish-review",
)
profile = registry.profile
node_policy = NodeGatePolicy(
    mode=GatePolicyMode.REQUIRED,
    profile_ref=profile.ref,
    profile_version=profile.version,
    profile_digest=profile.digest,
)

plane = ControlPlane(service, gate_fn=registry.to_gate_fn())
```

The workflow blueprint must persist the matching `NodeGatePolicy` before
execution. The control plane sees only the resulting `GateFn` and consumes its
proposal-bound `GateResult`.

`GateResult` is the sole gate authority for two explicit subject types:

- `EpisodeGateSubject` binds session, node, execution, trace, immutable outcome
  digest, and the Harness proposal.
- `SessionGateSubject` binds the Orchestrator's terminal
  `SessionTransitionProposal`, including exact workflow identity and references
  to every committed node transition authorization.

This union is not a policy language. Node episodes use the persisted node
policy/profile; DAG exhaustion uses one built-in session-transition integrity
contract. A `PASS` authorizes only the proposal whose digest is bound into the
result. A halt cannot become success without a stable external decision, and
`APPROVE` still executes the original proposal kind.

## 6. Ownership Invariants

1. Only `gating` defines `GateEvaluator`; cross-layer result and policy contracts
   are control-owned.
2. `GateContract` is data; do not embed logic in it. Logic lives in the evaluator.
3. Evaluators do not mutate `RuntimeSession`; they only produce evaluator results.
4. Only control consumes `GateResult` and authorizes a proposal transition.
5. A gate is never implicit: each node persists either a required profile or the
   canonical no-gate policy before execution.
6. Gate evaluation is side-effect free and bound to the exact session version;
   version drift before commit rejects the transition rather than reusing a
   stale result.

## 7. What's Out of P0

- **LLM-as-judge verifier runner** — requires harness backend wired through; lands in a later verifier slice. `VerifierFeedbackEvaluator` only consumes typed results.
- **Distributed evaluator workers** — evaluators are local async calls; remote evaluators come in P2.
- **Gate DSL/parser** — this slice defines no policy language and no dynamic
  evaluator loading path.
- **Differential gates** — comparing N reports against each other for consensus is P3.

## 8. Heritage Diff vs Reference Project

| Reference (`short-video-maker`) | HydraMind P0 | Action |
|---|---|---|
| `_GATE_AUTHORITY` hard-coded dict | `GateContract.triggers` + `applies_to_nodes` | Data, not code |
| `AudioDeliveryGateEvaluator` class | `examples/short_video/` after S6 | Out of framework |
| Gate as ad-hoc dict in `report['gate_triggers']` | Typed `Gate` model + `GateContract` | Static checking |
| Gate evaluator constructed inside ControlPlane | Composed externally, injected via `registry.to_gate_fn()` | Inversion of control |
