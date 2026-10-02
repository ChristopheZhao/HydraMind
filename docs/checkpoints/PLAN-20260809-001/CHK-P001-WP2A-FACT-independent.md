# CHK-P001-WP2A-FACT — Main-side independent verification

- Date: 2026-09-11T00:37:05Z
- Reviewer: main session (non-executor), WSL, main venv with `PYTHONPATH=<worktree>/src`.
- Worktree: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` @ `ad3b56e` (uncommitted WP0R + WP1 + WP2a).
- Executor evidence read: `CHK-P001-WP2A-FACT-evidence.md` (worktree). Two executors (first cut off by session limit after building the Control side; second finished tests/evidence).

## Independent reruns

| Command | Executor | Independent | Match |
|---|---|---|---|
| RED module plain | 29 passed, 3 xfailed | 29 passed, 3 xfailed | yes |
| RED `--runxfail` failing ids | R-06, R-07(a), R-07(b) | exactly those three | yes |
| `tests/control/test_plan001_coordination_decision.py` | 49 passed | 49 passed | yes |
| Full suite | 1523 passed, 3 xfailed, 0 failed | 1523 passed, 3 xfailed (86s) | yes |
| Ruff src+tests / mypy --strict | clean / 150 files | clean / 150 files | yes |
| harness/, gating/, planning*, agent.py, goal_agent.py diff | none | none | yes |

## Source review against WP2 contract §2 WP2a, §4, §7

- Fact: `DurableCoordinationDecision` frozen with the judgment's fields; `DurableInteraction.decisions` is the only new durable field; `DurableTurn`/`DurableMessage` unchanged. PASS.
- Single writer + atomic write: `commit_durable_child_execution` appends the decision in the same write as the coordinator turn; `_coordination_fact` re-parses the committed content, requires equality with the supplied decision, rejects self-target, non-member target, duplicate producer index, decision after conclude, invalid context_refs; worker turns cannot carry a decision. No default anywhere. PASS.
- Admission: `_assert_coordination_facts` re-binds every stored decision (interaction id, id derivation, monotonic producer index, producer is coordinator, producer outcome digest, re-parsed content digest and target) before any effect; `_assert_adaptive_actor_admissible`: no decision → coordinator only; conclude → nobody; unconsumed assign → target only; consumed → coordinator at producer+2. Static recipes untouched. PASS (R-03, R-08 semantics).
- Completion: adaptive interactions complete only on a conclude produced by the last committed turn; static recipes keep all-members rules; COORDINATOR_SUMMARY source is the conclude message; PLAN-002 recompute pattern retained. PASS (R-05).
- Projection: pure parser in control (Control cannot import orchestration) with `orchestration/coordination_projection.py` as the seam; canonical shape `{"assignment": {target, instruction, expected_output?, context_refs?}}` / `{"conclude": {"summary"}}`; target and instruction required; any other shape → None. Consistent with the delegation survey §4. PASS.
- Loop: `NativeTeamInteractionRuntime._next_adaptive_turn` derives the actor only from recorded decisions; consumption derived from the target's COMPLETED turn at producer+1; scheduler never consulted for COORDINATOR topology; kernel adaptive `next_turn` raises `AdaptiveRecipeError` (fail closed). Coordinator now reads all committed returns; worker visibility deliberately untouched (WP2b). PASS (R-01, R-02, R-04 trajectory).
- Negative cases: no fallback to member order, previous target, or "closest" member; no ledger/FSM/registry; no handoff; budget path unchanged. PASS.

## Deviations — reviewer position

1. `collaboration_member.py` 3-line kwarg pass-through (whitelist amendment, approved during execution). ACCEPTED.
2. Parser + digest placed in `control/interaction_state.py` with an orchestration seam (approved during execution). ACCEPTED; Control validates an Agent-produced decision, it does not produce one.
3. `kernel/scheduler.py` adaptive `next_turn` fails closed now (contract listed "Kernel no longer owns next-actor logic" under WP2b). Pulled forward so no code path can fall back to member order. ACCEPTED as an early, narrower version of the WP2b item; WP2b still owns DELEGATION removal.
4. R-05 completion half and R-08[unknown_member] re-based on the now-reachable premise per the lead's ruling; asserted semantics preserved and strengthened (turns exactly `(coordinator,)`; `decisions == ()`, `messages == ()` on rejection). ACCEPTED as premise migration.
5. R-06 marker re-armed to `strict=True` on a non-vacuous three-decision fixture; genuine WP2b RED. ACCEPTED (strengthening).
6. Existing-test ledger covers kernel scheduler (coordinator/delegation tests replaced by "never takes its next actor from the scheduler" ×3), `test_collaboration_runtime.py`, `test_collaboration.py`, `test_durable_interaction.py`, `test_plan002_outcome_truth.py`; snapshots and `test_native_team_e2e.py` pass unmodified. Reviewed; semantic changes only.

## Verdict input

WP2a done signals observed. Recommend `pass`. Under the accepted WP2 contract the next scope is WP2b in the same worktree: worker visibility (task input + assign message + context_refs originals), resume premise migration for R-07, `in_reply_to` return edge, D1-a DELEGATION removal with RED-case migration to TEAM/COORDINATOR, docs (40-orchestration, ADR-0008 addendum).
