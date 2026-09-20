# CHK-P001-WP0R — Durable-sufficiency judgment

- Plan: `PLAN-20260809-001` / slice `WP0R`
- Base: `main@ad3b56e2e7bdc5a16381125d421de158dda6d94e`
- Inputs: `dev-notes/plans/PLAN-20260809-001-WP0R-contract.md` §durable_binding_boundary (five binding questions), `PLAN-20260809-001-WP0R-RED-contract.md` §7 (reuse-first / minimum-gap gate), `CHK-P001-WP0R-RED-evidence.md` (RED runs), `src/hydramind/control/interaction_state.py`, `session_durable_interactions.py`, `kernel/contracts.py`
- Status: executor judgment, for independent review. Nothing here is implemented.

## 1. Conclusion

**One minimal typed immutable coordination fact inside `DurableInteraction` is required.** The existing fields (`DurableMessage.in_reply_to`, kernel `Message.recipients`, kernel `Turn.metadata`) cannot express `assignment → worker → return → conclude → resume` because, on the base, nothing durable exists BEFORE a worker's admission that names a target, nothing binds a parsed decision to its producer's admitted outcome, and completion reads only `member_ids`.

## 2. The five binding questions, answered from the RED runs

### Q1. Can a Coordinator assignment be bound unambiguously to its producer turn, admitted outcome/GateResult, interaction and target Worker?

**No, not with existing fields.** The only durable carrier of what the coordinator said is `DurableMessage.content` of its turn (R-02 traces: `(2, coordinator, {"assignment":{"target":"worker_b"…}})`). That content:

- is a compact re-serialisation produced by `default_report_builder` (`agent_invocation.py:81-88`), not the literal output, and is never parsed into a target anywhere downstream (R-02: assignment(A) and assignment(B) yield the same trajectory; R-03: `assignment(worker_z)` is committed and completes);
- has no field for a target, and `DurableTurn` has no assignment reference or producer-role field (`interaction_state.py:56-100`);
- is bound to its producer only by `message.turn_index == turn.turn_index` and the content equality check in `_assert_committed_turn_reusable`, which runs at the FINAL commit, after every worker effect (R-08 `producer_outcome_mismatch`: both workers acted, then `committed child message is incomplete`).

### Q2. Can a Worker execution prove it was caused by that assignment, rather than Orchestration having built the same request digest?

**No.** Worker admission (`_assert_turn_binding`, `session_durable_interactions.py:161-185`) binds `agent_id / attempt_id / parent_execution_id / harness_id / trace_id / request_digest` and nothing else. R-01 and R-07(a) show a worker admitted with no assignment at all (TEAM/COORDINATOR) or against an assignment naming someone else. The `request_digest` incidentally covers seed messages, so under DELEGATION a tampered coordinator message is caught when a recovered PENDING worker turn already exists (evidence §5 aside) — but that is the identity of the worker's INPUT, not a causal link: with no prior worker turn the tampered fact flows straight through (R-08 rows), and under TEAM/COORDINATOR the worker's request contains no coordinator content at all.

### Q3. Can a Worker result be bound back to the specific assignment and be consumed only by the Coordinator?

**No.** `DurableMessage.in_reply_to` exists but is never written (`commit_durable_child_execution` builds the message at `session_durable_interactions.py:558-566` without it); `DurableMessage` has no recipient field; kernel `Message.recipients` is never populated and has no durable counterpart. R-04 shows worker_a's result consumed by worker_b, never by the coordinator; R-06 shows a delegate reading a peer result; R-07(b) shows resume continuing to the next worker instead of returning the result to the hub.

### Q4. Can a Coordinator conclude be bound to its producer outcome and authorise interaction completion?

**No.** Completion is `{turn.agent_id} == set(member_ids)` + contiguous indices + one message per turn (`session_durable_interactions.py:666-675`), and for non-COLLECT `len(turns) == len(members)` (`interaction_result_binding.py:70-71`). R-05 phase 2: a gated coordinator conclude with the other members unacted is rejected with `cannot complete before every declared member turn`; phase 1: the conclude is committed as an ordinary message and the loop continues. There is no durable place to record "the producer of turn N, with outcome digest D, concluded".

### Q5. Can a fresh resume recover the exact pending operation from those facts, without re-running the scheduler or re-asking a completed decision?

**No.** `seed_from_durable` reloads COMPLETED turns/messages and the SAME strategy re-derives the next actor (`collaboration_runtime.py:67-128`). R-07(a): assignment(B) committed → resume runs A. R-07(b): A's result committed → resume runs B. R-08: an invalid fact is reloaded as context and workers act. Completed decisions are not re-asked (control test green) only because the coordinator's turn is in the acted set — the decision itself is never consulted.

## 3. Why the zero-new-field mapping fails

| Candidate | What it could carry | Why it cannot express the chain |
|---|---|---|
| `DurableMessage.in_reply_to` (exists, unused) | worker result message → coordinator's assignment message id | It lives on the REPLY, which exists only after the worker's turn commits. It cannot gate the worker's admission (pre-effect), cannot name a target before execution, and cannot carry conclude authority. Reusable for the return edge only (see §4). |
| kernel `Message.recipients` (`kernel/contracts.py:61`) | target member on the coordinator's message | Ephemeral kernel value, never populated, no durable counterpart. Making it durable is a new `DurableMessage` field, and a recipient list on a message is a routing fact, not a producer-outcome-bound decision (no outcome digest, no kind, no consumption). |
| kernel `Turn.metadata` (`kernel/contracts.py:88`) | free-form decision on the coordinator's turn | Ephemeral, untyped, no durable counterpart; `DurableTurn` has no metadata. A free-form dict would reintroduce "projection invents semantics" (R-03/R-11a) rather than a typed, validated fact. |
| `DurableTurn.request_digest` | identity of a worker's input | Identity of the request Orchestration built, not evidence that a Coordinator decision caused it (Q2). |
| `DurableProtocolOutcome` | typed vote/coordinator result at completion | Written once at completion; cannot carry per-step assignments or gate admission. |

Three structural gaps remain whatever mapping is chosen: (1) no durable fact precedes the worker's admission; (2) no field binds a parsed decision to `DurableTurn.admitted_outcome_digest` of its producer; (3) the completion rule reads `member_ids`, so conclude has nowhere to land. Hence one typed fact.

## 4. Field-level draft of the single coordination fact (NOT implemented)

Placement: `DurableInteraction.decisions: tuple[DurableCoordinationDecision, ...] = ()` — an append-only sequence of one frozen pydantic model, inside the existing aggregate. No new aggregate, FSM, registry, ledger or outbox. Every existing turn/message/lease/gate primitive is reused unchanged.

```text
DurableCoordinationDecision (frozen)
  id: str                         = f"decision-{interaction_id}-{producer_turn_index}"
  interaction_id: str             # binds to the aggregate; foreign id fails closed (R-08 cross_interaction)
  producer_turn_index: int        # the coordinator's committed turn that produced it
  producer_agent_id: str          # must equal protocol.coordinator_id re-read from the admitted mas_team
  producer_outcome_digest: str    # must equal DurableTurn.admitted_outcome_digest of that turn (R-08 mismatch)
  kind: Literal["assign", "conclude"]
  target_agent_id: str | None     # assign: a declared non-coordinator member (R-03 worker_z fails closed); conclude: None
  decision_digest: str            # sha256 of the canonical parsed decision the typed projection extracted from the producer's admitted outcome
  recorded_at: datetime
```

Who writes it, when: Control (`SessionService`, single writer) in the same atomic commit as the coordinator turn's `commit_durable_child_execution`. Orchestration's typed projection PARSES the admitted outcome content into `kind/target` and hands it to Control alongside the outcome; Control re-derives `decision_digest` from the committed outcome (PLAN-002 recompute pattern) and refuses a decision that does not match, names a non-member, or names the coordinator. A missing/malformed decision writes NOTHING — there is no default.

What it binds (each edge maps to a RED):

| Edge | Rule Control enforces from the fact | RED it closes |
|---|---|---|
| assignment → worker | `admit_child_execution` for a non-coordinator actor requires the latest decision to be `assign` with `target_agent_id == actor_id` and `producer_turn_index == turn_index - 1`; otherwise fail closed before any effect | R-02, R-03, R-08 |
| first effect | with no decision recorded, only `actor_id == coordinator_id` may be admitted | R-01 |
| worker → return | the worker's committed `DurableMessage.in_reply_to` is set to the producer's message id `msg-{interaction_id}-{producer_turn_index}-{coordinator}` (reuses the existing field); the turn after a consumed `assign` must be the coordinator's | R-04, R-07(b) |
| conclude → completion | `commit_durable_interaction_result` requires the latest decision to be `conclude` whose `producer_turn_index` is the last committed turn; the `member_ids` set-equality and one-turn-per-member clauses are replaced for adaptive coordinator interactions | R-05 |
| resume | the pending operation is read from the last decision: `assign` unconsumed → admit target; `assign` consumed (target turn COMPLETED) → coordinator turn; `conclude` → completion; no decision and no turns → initial coordinator episode. No strategy call. | R-07(a)/(b), R-08 |
| visibility | a worker's seed is the task input plus the producer message of its `assign`; peer results are not visible unless the coordinator's later message carries them | R-06 |

Consumption is not a mutable field: it is derived from the existence of the target's COMPLETED turn at index `producer_turn_index + 1` (turn indices are already contiguous and Control-owned), so the fact stays immutable.

Out of scope for this fact (stays with WP1): the planner/vote defaults (R-11a/b) and the tie failure path (R-11c) are not coordination facts; R-11(c) is a `try/except` boundary in `collaboration_team.py`, R-11(a)/(b) are ingestion/aggregation rules. R-09 is a capability-surface removal, not a durable change.

## 5. Notes for the reviewer

- The fact reuses `in_reply_to` for the return edge, so the message aggregate gains no field.
- `DurableTurn` gains no field; the producer role is still re-derived from the admitted `mas_team` as today (`interaction_result_binding.py:55-62`).
- The `default_report_builder` JSON parsing (`agent_invocation.py:81-88`) is the natural seam where a typed projection already sees the coordinator's structured output, but it discards the literal text; WP2 should decide whether the projection reads `report.output` or the raw content, and the `decision_digest` must be computed from whichever is committed.
- Snapshot tests that will move when the field lands (audit §8): `tests/contract/test_public_api_snapshot.py`, `test_event_detail_schema.py:53`, `test_architecture_invariants.py`; plus every "all members acted" completion test listed under audit §8 "Tests that must change".
