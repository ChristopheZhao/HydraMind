# 30 — Gating as a First-Class Contract

> Differentiation Anchor #2. In most MAS frameworks, "checkpoints" are callback hooks bolted onto a workflow. In HydraMind, gates are typed contracts evaluated by named evaluators. A gate reports check facts and authorizes or does not authorize one proposal; it is the only way a proposal is authorized, and it never decides what happens to a proposal it does not authorize (ADR-0015).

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
| Routing of a non-authorized result | fixed Control route table (ADR-0015 D2) |
| Task evidence | `VerifierResult` / `FeedbackRecord` on `AgentReport` |

The control plane accepts a single `GateFn`. Gating provides
`GateRegistry.to_gate_fn()` that composes an immutable evaluator profile into
that function. The persisted node policy must match the profile before a
proposal can be authorized; a missing or mismatched policy fails closed.

## 2. GateContract — the typed declaration

```python
class CheckCategory(StrEnum):
    LEGALITY    # a failure ends the node and session (route R1)
    DELIVERY    # a failure is routed to the orchestrator or a human (R3/R4)

class GateContract(BaseModel):
    ref: str
    version: str = "1"
    description: str = ""
    triggers: tuple[str, ...] = ()         # boundary_event names that fire this gate
    applies_to_nodes: tuple[str, ...] = () # empty = all nodes
    category: CheckCategory = CheckCategory.DELIVERY
```

The contract declares what its check guards; it never declares a severity, a
timeout or who acts next. An evaluator's fact must carry its contract's category.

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
applicable evaluator returns check facts; `None` is an `unverifiable` fact. An
evaluator exception, or a returned fact whose contract identity, category or evidence
references do not match (`EvaluatorContractError`), is a runtime error and propagates —
it is never turned into a fact.

Evaluators should prefer typed `VerifierResult` / `FeedbackRecord` evidence
when they need to explain task delivery status or repair guidance. A `GateResult`
answers whether the state machine may advance; verifier feedback answers why a
task is or is not acceptable.

Each fact has a category (`legality` | `delivery`), a status
(`passed` | `failed` | `unverifiable`), a `reason_code`, and evidence bound to this
execution and contract. The gate authorizes the original proposal only when every
fact passed. The canonical no-gate policy declares that no domain gate is required;
mandatory execution-legality and proof-source checks still apply. Otherwise the
gate does not authorize, and Control routes by the fixed table:

| Facts | Route | Allowed |
|---|---|---|
| any legality failed | FAILED | nothing; not overridable |
| any unverifiable | node suspended for a human | redo / fail |
| any delivery failed, autonomous | orchestrator | redo / replace / accept / fail_session |
| any delivery failed, declared | node suspended for a human | redo / fail / accept |
| all passed, FAIL proposal, autonomous (R5a) | node suspended for the orchestrator | redo / replace / fail_session |
| all passed | execute original proposal | — |

An accept names exactly the failed delivery facts it accepts (by `evaluator_ref`, the
fact identity) in `accepted_checks` of the decision fact, for a human or the
orchestrator alike. A decision outside its row (which actor may choose which
disposition is `ALLOWED_DISPOSITIONS` in the same module) is a typed zero-write
`DecisionRefusedError`; for the orchestrator the refused round stays counted.
A new row needs an ADR. The table is `control/gate_routes.py`, the
only fact-to-route mapping; `RuntimeDecision.gate_route` carries the row to Orchestration
(ADR-0015 D1/D2, ADR-0016).

The gate does not judge the execution itself. Binding of the outcome to its execution
(session, node, current execution, lease, evidence references) is admission legality:
an unbound outcome is refused with zero writes before any gate runs. An execution
failure (a harness FAIL proposal, its failure category, `report.error`) is a result
fact, not a legality failure; the gate authorizes it like any proposal, subject to the
declared checks. In an autonomous session the authorized FAIL stops for the orchestrator
(R5a, ADR-0016); that a failed node ends a declared session is a recipe rule applied
by Control on commit, not a gate check.

Structural gaps are unverifiable facts (R2): a missing or mismatched policy or profile,
a missing required verifier gate, no applicable evaluator, unproven task-contract
provenance, a missing gate callable, and an evaluator returning nothing.

At the Control-to-Gate composition boundary, mandatory deterministic checks are
combined with the configured gate's facts. A tool-permission violation remains a
legality failure under NO_GATE_REQUIRED or a custom GateFn. Missing or mismatched
proof occurrence identity and missing required node proof are unverifiable facts.
The commit boundary verifies these mandatory facts again; an authorizing result
cannot erase them. A configured gate's runtime exception still propagates.

Task verifiers bind each newly produced proof to its session, node, execution and
trace, in addition to its contract identity. Existing proof is never relabeled for
a new occurrence. Parent task verification remains at the session-node boundary;
a child sharing its parent's node key does not inherit that task-proof obligation.
A parent's legality facts can reference a committed child's legality failure,
after verifying the child outcome, GateResult and parent task-spec identity. This
also supports a parent interrupted before its own commit, without rerunning the
refused child or converting its legality failure into an ordinary FAIL proposal.

## 4. Built-in Evaluators (P0)

| Evaluator | Purpose |
|---|---|
| `SchemaCheckEvaluator` | Validate `AgentReport.output` against a Pydantic model; one delivery fact, passed or failed |
| `VerifierFeedbackEvaluator` | One delivery fact over exact, provenance-bearing typed `VerifierResult` coverage: failed when deterministic proof failed, unverifiable when proof is missing, degraded, or inconsistent |

Human approval and timeouts are not gates: a human decides at a declared decision
point (ADR-0015 D4) and a timeout is a runtime fact (WP2).

Verifier evidence should be produced before the control decision, not inside the
gate. `TaskContractVerifierRunner` is the first deterministic runner: it checks
`TaskContract.expected_artifacts` under the run artifact root, emits
provenance-bearing `VerifierResult` / `FeedbackRecord` evidence, and leaves state
mutation to `ControlPlane` + `SessionService`. The gate remains the authorization
surface: it reports the verifier facts and authorizes or not; Control routes the rest.

Shared Control workflow admission rejects mandatory TaskContract obligations
without an implemented, contract-activated proof producer. Current proof covers
expected artifacts (artifact.exists) and declared-artifact local asset containment.
A semantic rubric is not a proof obligation (ADR-0015 D7): the quality contract forbids
unknown fields, so declaring one is refused. Numeric/content thresholds,
TaskContract acceptance_criteria/negative_cases, and unknown or inactive verifier_refs
fail closed; they are not dropped. A goal's own quality contract is checked at goal
admission, before any model call. Explicit refs
must name proof activated by this contract, not internal degraded/provenance summaries.
The configured execution entry must also supply the corresponding actual runner.

Admission and Gate coverage share the same required-proof derivation. A capability
declaration is not evidence: exact coverage, duplicate rejection, profile, provenance,
and typed proof checks remain unchanged. A disabled/empty quality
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
from hydramind.gating import GateContract, GateRegistry, SchemaCheckEvaluator

registry = GateRegistry(
    (
        SchemaCheckEvaluator(
            GateContract(ref="publish_schema", applies_to_nodes=("publish",)),
            PublishedArticle,
        ),
    ),
    profile_ref="product.publish-schema",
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
contract. An all-passed result authorizes only the proposal whose digest is bound
into the result. A non-authorized result cannot become success except through the route table:
an orchestrator or human decision fact that accepts the named delivery facts. Legality
failures and unverifiable results can never be accepted.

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

- **LLM-as-judge in the gate** — deliberately never (ADR-0015 D7). LLM review is an MAS role; its verdict may enter the route table only as an evidence-bound fact whose presence and binding, not content, the gate checks.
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
