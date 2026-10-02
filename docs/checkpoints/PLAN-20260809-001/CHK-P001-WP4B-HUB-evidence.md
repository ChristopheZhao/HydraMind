# CHK-P001-WP4B-HUB — Evidence (executor)

- Plan: `PLAN-20260809-001`
- Slice: WP4b — hub lift (contract `dev-notes/plans/PLAN-20260809-001-WP4-contract.md` §2 WP4b items 1–6, §4 WP4b done signals, §5 stop-rules; ADR-0013 Centralized MAS)
- HEAD: `d79937a`; worktree / branch: `/mnt/d/code/agent/framework/HydraMind-plan-20260809-001-wp0r` / `codex/plan-20260809-001-wp0r` (WP4a + WP4b uncommitted; nothing staged, committed or pushed)
- Interpreter: `PYTHONPATH=<worktree>/src PYTHONDONTWRITEBYTECODE=1 <main>/.venv/bin/python` (3.11.13)
- Baseline at WP4a (CHK-P001-WP4A-RELOCATE): full suite 1536 passed / 0 failed; net src −247 vs HEAD
- Date: 2026-09-27

## 1. Hub actor id and mode field (the two design decisions)

| Decision | Choice | Where |
|---|---|---|
| Hub actor id | Reserved constant `hydramind.mas.ORCHESTRATOR_ACTOR_ID == "orchestrator"`; never a roster member (`TeamSpec` rejects a member with that id). Its turns are child episodes of the node execution under the **node's role and instructions** plus the built-in coordination prompt; `validate_interaction_result_binding` maps the hub's role to `node.role`. Control never reads the hub id from a caller: `enabled_slots` emits it from the admitted protocol and admission compares `actor_id` against that set. | `mas/contracts.py:18`, `mas/protocol_semantics.py`, `control/interaction_result_binding.py:95-98`, `orchestration/collaboration_team.py::_orchestrator_for`, `orchestration/builtin_prompts/orchestrator.py` |
| Mode field | `CollaborationProtocol.orchestration: Literal["declared", "autonomous"]` (alias `OrchestrationMode`, no new enum, S2). Default `declared` for user-declared recipes (same standing as the `topology`/`aggregation` defaults); a planner payload must state it (`planning_payloads._REQUIRED_PROTOCOL_FIELDS`). Validators: `autonomous` ⇒ `mode=team`, `topology=broadcast`, `aggregation=coordinator_summary`; `coordinator_summary` ⇒ `autonomous` (never inferred from the aggregation). | set: plan projection / YAML (`mas/contracts.py`); recorded: the admitted `mas_team` in the session's digest-bound blueprint, read by `admitted_team_spec` at first admission (`start_durable_interaction`), every later admission and completion — **no durable label restates it** (G-01: a caller label is something Control must never read, so none was added; the existing `protocol_mode`/`topology` labels are still cross-checked against the admitted team); dispatched: `protocol_semantics` `match (protocol.orchestration, protocol.topology)`, Control `_autonomous(team)`, runtime `_autonomous`, prompt/planner via `get_args(OrchestrationMode)` |

## 2. Items A–G — files / lines before → after

| Item | Before (WP4a state) | After |
|---|---|---|
| A. Orchestrator produces the decision | hub = `coordinator_id` member; `NativeTeamMemberRunner.run(member=coordinator)` with `decision_projection`; parent episode skips the tool loop | `collaboration_team.py::_orchestrator_for` builds `AgentSpec(id=ORCHESTRATOR_ACTOR_ID, role=request.agent_role, instructions=render_orchestrator_instructions(request.system, team))`; the runtime schedules it (`NativeTeamScheduledTurn.actor`, `is_orchestrator_turn`) and the SAME member-runner path runs it as a child episode (admission → Harness → Gate → atomic commit with the decision, `decision_projection` on orchestrator turns only). Hub tools follow the existing rule for an actor with no declared tools (the node's tool pool). `coordination_projection` parses that turn's content (docstring only). `agent_invocation.py` / `agent.py` / `goal_agent.py` untouched: the parent episode still drives, the hub turn is its child episode. New prompt module `builtin_prompts/orchestrator.py` (36 lines) exported from `builtin_prompts/__init__.py` |
| B. Retire `coordinator_id`, explicit mode | `CollaborationProtocol.coordinator_id` + 2 validators; `TeamSpec` coordinator checks; `CollaborationTopology.COORDINATOR`; `EXECUTED_TOPOLOGIES`/pairs include COORDINATOR; Control `_adaptive = topology is COORDINATOR` | field, validators and enum value removed; `orchestration` field + validators (`mas/contracts.py:98-147`); `TeamSpec` rejects the reserved id (`:210-213`); `capability.py` envelope = 3 declared pairs; `protocol_semantics` dispatches on `(orchestration, topology)`; Control `_autonomous(team)` (`session_durable_interactions.py:403`), hub id constant in `_assert_coordination_facts`/`_assert_enabled`/commit; `interaction_result_binding.py` autonomous check + hub role; planner prompt/shape advertise `orchestration` and drop `coordinator_id`; `planning_payloads` requires it |
| C. Leaf sub-agents | admission resolved `execution_id` only via `find_attempt_by_id` ("not found") | explicit rule `SessionService.admit_child_execution` (`session_service.py:734-746`): a requesting parent that is any durable turn's `attempt_id` is rejected before any write ("a sub-agent episode … may not spawn or assign"). Sub-agents still cannot carry a decision (`admissible_decision`) nor end the interaction (`is_complete` = orchestrator conclude) |
| D. `assign` names roster members only | `admissible_decision` target ∈ members (kept) | verified + tests: non-roster target rejected with zero writes (existing `unknown-member`, R-03/R-08) and new `test_new_sub_agent_enters_only_through_an_admitted_workflow_revision` (a `WorkflowRevision` widening `mas_team` before the node runs admits the same assign; Control refuses to revise an active node, so the revision precedes the node's execution as in the session-level `revise_plan → requeue` path) |
| E. COLLECT on the autonomous recipe removed | `team/coordinator/collect` recipe executed; `CoordinatorOutcome.coordinator_id` | `autonomous` requires `coordinator_summary` (validator); support label and parametrizations removed; `CoordinatorOutcome` keeps its name (documented) but drops `coordinator_id` (the producer is always the orchestrator; required so `grep coordinator_id src` is empty); `AggregationStrategy.COORDINATOR_SUMMARY` name kept |
| F. RED matrix migration | hub = `coordinator` member, roster [C, A, B], two recipes | hub = `ORCHESTRATOR`, roster [A, B], node role = `"orchestrator"` so the model seam records hub effects under the hub id; one recipe `team/autonomous` — ledger §3 |
| G. Docs | ADR-0013 Proposed; ADR-0007/0009 unamended; overview "agent-native kernel … not a separate layer"; 40 §7/§7.1 coordinator vocabulary | ADR-0013 → Accepted + realized field names (+numbering note: the file already has a 2026-06-18 ADR-0013; references say "ADR-0013 (Centralized MAS)"); ADR-0007 and ADR-0009 status-line amendments with notes (convention: accepted ADRs amended by pointer, not rewritten); `00-overview.md` §2 protocol-semantics sentence, ownership row "Protocol semantics → `hydramind.mas` (pure)", vocabulary block (orchestrator / sub-agent / two modes / mechanism vs policy, opposite of XACML); `40-orchestration.md` §7 bullets + mode paragraph, §7.1 rewritten as "Autonomous orchestration"; `96 §6` mas row; `examples/native_team/README.md` protocol comments; `test_architecture_invariants.py` two ADR-0007 "kernel" quotes reworded |

Not touched: `harness/`, `gating/`, `planning.py`, `planning_invocation.py`, `planning_contracts.py`, `control/workflow_contract.py`, `agent.py`, `goal_agent.py`, `agent_invocation.py`, `agent_execution.py`, PLAN-002 provider/retry, PLAN-003 profile binding, `mas/protocol_outcomes.py` tally, VOTE tie deadlock.

## 3. RED migration ledger (R-01..R-11): premise before → after, assertion preserved

Common premise change: `COORDINATOR` ("coordinator" member) → `ORCHESTRATOR` (`ORCHESTRATOR_ACTOR_ID`, the node's own role); `hub_team` roster [A, B]; `HUB_RECIPES = ("team/autonomous",)`.

| Case | Premise before → after | Assertion preserved |
|---|---|---|
| positive control `…follows_the_coordinator_decisions` | ×2 recipes → ×1 (collect recipe gone, item E) | trajectory `(hub, B, hub)`, decisions `[assign B, conclude]`, session COMPLETED |
| R-01 | facts payload `coordinator_id` → `hub_actor` / `orchestration` | first child effect is the hub |
| R-02 | ×4 → ×2 (recipe axis collapsed) | hub said `target`, only `target` ran |
| R-03 | hub script keyed by `ORCHESTRATOR` | empty/malformed/unknown-member ⇒ zero sub-agent effects, one (pending) turn |
| R-04 | — | `(hub, A, hub)`, only the hub saw A's output |
| R-05 | collect recipe → autonomous; the replay passes the typed outcome the executor committed (`coordinator=committed.outcome.coordinator`) | zero sub-agent effects; idempotent replay; completion from the conclude with only the hub's turn |
| R-06 (×2) | — | B's seed = its assign only; hub reads every return |
| R-07 (×3) | — | resume runs exactly the assigned sub-agent / returns to the hub / reuses committed turns |
| R-08 (×3) | `_tamper_coordinator_message` selects `sender == ORCHESTRATOR` | non-member target rejected at commit; corrupt fact rejected before any sub-agent effect |
| R-09 (×4) | — | DEBATE rejected/unadvertised; static recipes executable |
| R-10 | ×2 → ×1; `else: outcome is None` branch dropped | every effect admitted → child Harness → gated → committed; return edge; typed summary |
| R-11 (×6) | — | planner fails closed; vote wire/durable truth |

Module: 32 ids → **28 ids** (−4 = the `team/coordinator/collect` parametrizations of the positive control, R-02 ×2, R-10). Every semantic case remains expressible; plain and `--runxfail` both 28/28.

## 4. Existing-test ledger (every changed id)

| File | Change | Kind |
|---|---|---|
| `test_plan001_wp2b_ownership.py` | `COORDINATOR→ORCHESTRATOR`; `test_three_decision_trajectory…` ×2→×1 (−1); `…returns_to_the_coordinator` → `…returns_to_the_orchestrator` (rename); delegation team built without the removed fields | premise migration |
| `test_plan001_coordination_decision.py` | `LEAD = ORCHESTRATOR_ACTOR_ID`, `MEMBERS = (writer, reviewer)`, node role = LEAD; `hub_team(mode, topology, members)`; `open_hub(revise_to=)`; error-text matches `coordinator`→`orchestrator`; static cases act writer/reviewer only; `test_collect_hub_follows_the_same_rules…` removed (−1, item E); `complete()`/sqlite replay use `CoordinatorOutcome(summary=…)`; G-01 probe label `broadcast`→`pipeline` (the true topology is now broadcast) | premise migration; +4 new ids (§5) |
| `tests/mas/test_capability.py` | COORDINATOR-topology params removed: `test_debate_is_rejected_on_every_topology` ×3→×2 (−1), `…rejects_unsupported_mode_topology_pairs` ×2→×1 (−1); `test_coordinator_topology_and_summary…` → `test_autonomous_orchestration_and_summary_aggregation_are_executed` (rename, asserts the topology value is gone); autonomous protocol in the per-axis matrix; pair matrix = 3 pairs | envelope change |
| `tests/mas/test_contracts.py` | `test_team_rejects_unknown_coordinator_id` → `test_team_rejects_the_reserved_orchestrator_id`; `test_coordinator_summary_requires_coordinator_topology_and_identity` → `test_coordinator_summary_requires_autonomous_orchestration`; `test_coordinator_topology_requires_coordinator_identity` → `test_autonomous_orchestration_requires_team_broadcast_and_summary` (3 renames, 0 net); round-trip asserts `orchestration == "declared"` | mode-explicit contract |
| `test_protocol_semantics_invariants.py` | param id `team/coordinator` → `team/autonomous` (3 ids renamed); `_runtime()` supplies the orchestrator spec; `scheduled.member`→`.actor`, `record_member_message`→`record_message`; chosen-actor check over `(LEAD, *members)` | API rename |
| `test_collaboration_runtime.py` | `_coordinator_team` → `_autonomous_team` + `_autonomous_runtime`; `test_coordinator_runtime_follows…` → `test_autonomous_runtime_follows…`, `…fails_closed_without_a_decision` renamed; hub id `HUB`, topology `broadcast`; `is_coordinator_handoff` → `is_orchestrator_turn`; +1 `test_autonomous_runtime_requires_the_orchestrator_spec` | API rename + premise |
| `test_collaboration.py` | `test_coordinator_topology_emits_handoff_to_coordinator` → `test_autonomous_orchestration_emits_handoff_to_the_orchestrator` (handoff detail `orchestrator`, actor = hub id); `test_coordinator_routes_workers…` → `test_orchestrator_routes_sub_agents_and_summary_aggregation_reduces` (results `[hub, reviewer, hub, writer, hub]`, seeds keyed by node role, `orchestrator_role` payload key, no `coordinator_id`); delegation team protocol `{"mode": "delegation"}` | premise migration |
| `test_collaboration_events.py` | fixture protocol autonomous; `coordinator_handoff` → `orchestrator_handoff`; detail `orchestrator` | API rename |
| `test_durable_interaction.py` | `test_coordinator_outcome_recorded_typed_and_durable`: roster (helper, checker), hub scripted under node role `coordinator`, turns `[hub, helper, hub]`, no `coordinator_id` assertion | premise migration |
| `test_plan002_outcome_truth.py` | `team_for("coordinator")` = autonomous team; gated fixture actors `(HUB, writer, HUB)` with `roles[HUB] = "coordinator"`; `("coordinator", "producer")` forgery param removed (−1: the artifact has no producer id); `CoordinatorOutcome(summary=…)`; damaged-source `topology` corruption `broadcast`→`pipeline` (the true value is now broadcast) | premise migration |
| `test_agent.py`, `test_dead_surface_freeze.py`, `test_native_mas_planning.py` | `CollaborationProtocol(coordinator_id=…)` → `CollaborationProtocol()`; detail/config asserts `orchestration == "declared"` | field removal |
| `test_plan001_wp1_planner_ingestion.py` | `_PROTOCOL` gains `orchestration`; expected dump drops `coordinator_id`; missing-axis param +`orchestration` (+1) | mode explicit |
| `test_planner_prompt_envelope.py` | topology no longer advertises `coordinator`; asserts the `orchestration` choice string and the new combination rules; `coordinator_id` absent from the prompt | prompt change |
| `test_planning_payloads.py` | planner team payload states `orchestration` | mode explicit |
| `test_protocol_outcomes.py` | `CoordinatorOutcome` payload without `coordinator_id` | item E |
| `public_api_snapshot.json` | `hydramind.mas` + `ORCHESTRATOR_ACTOR_ID`, `OrchestrationMode` (kernel entry stays removed) | intended API change |
| `test_architecture_invariants.py` | two ADR-0007 "kernel" quotes reworded (item G) | wording |

## 5. New tests

| Test | Proves |
|---|---|
| `test_plan001_coordination_decision.py::test_sub_agent_episode_cannot_spawn_or_assign` | leaf rule: a committed sub-agent's attempt id as requesting parent is rejected with zero writes; the node execution still admits the next turn |
| `…::test_new_sub_agent_enters_only_through_an_admitted_workflow_revision` | roster rule: assign to a non-roster id rejected (zero writes); after an admitted `WorkflowRevision` adds the member, the same assign is admitted and the member is enabled |
| `…::test_orchestration_mode_is_stated_never_inferred` | `coordinator_summary` alone rejected; autonomous+collect rejected (E); autonomous+pipeline rejected; defaults/explicit values |
| `…::test_declared_team_never_becomes_autonomous_from_a_decision_shaped_output` | a declared team's decision-shaped member output is not a decision (mode read from the admitted spec) |
| `tests/mas/test_contracts.py::test_team_rejects_the_reserved_orchestrator_id`, `…::test_autonomous_orchestration_requires_team_broadcast_and_summary` | reserved hub id; autonomous validators incl. unknown value `"coordinator"` |
| `test_collaboration_runtime.py::test_autonomous_runtime_requires_the_orchestrator_spec` | the runtime fails closed without the hub spec / with a non-reserved id |
| `test_plan001_wp1_planner_ingestion.py::test_partial_protocol_names_the_missing_axis[orchestration]` | planner payload must state the mode |

## 6. Commands / exit codes / counts

| Command | Result |
|---|---|
| `pytest tests -q -p no:cacheprovider` | **1533 passed, 0 failed** (44.3s, exit 0) |
| `pytest tests/orchestration/test_plan001_wp0r_red.py` plain / `--runxfail` | 28 passed / 28 passed |
| `pytest tests/control/test_plan001_coordination_decision.py` | 59 passed (56 − 1 + 4) |
| `pytest tests/orchestration/test_plan001_wp2b_ownership.py` | 9 passed (10 − 1) |
| `pytest tests/contract/test_protocol_semantics_invariants.py` | 20 passed |
| `pytest tests/contract/test_architecture_invariants.py` | 80 passed (pattern lists unchanged) |
| `ruff check src tests --no-cache` | All checks passed |
| `mypy --strict src` | Success: no issues found in 150 source files |
| `git diff --check` | clean |
| `grep -rn coordinator_id src` | empty (0 lines) |
| collected ids | 1533 (list saved by the executor for the reviewer's per-id diff) |

Full-suite delta vs 1536: −4 (RED collect params) −1 (wp2b param) −1 (`test_collect_hub…`) −2 (capability COORDINATOR params) −1 (plan002 producer forgery) +4 (coordination decision, §5) +1 (runtime spec test) +1 (ingestion axis) = **−3 → 1533**; renamed ids (0 net): 3 in `test_contracts`, 1 in `test_capability`, 2 in `test_collaboration_runtime`, 2 in `test_collaboration`, 1 in `test_plan001_wp2b_ownership`, 3 param ids in `test_protocol_semantics_invariants`.

## 7. Net line delta (src)

| Scope | Lines |
|---|---|
| tracked `src` vs HEAD (`git diff --numstat`) | +737 / −1394 = −657 (22 files) |
| untracked `mas/protocol_semantics.py` / `mas/coordination_decision.py` / `builtin_prompts/orchestrator.py` | 279 / 160 / 36 |
| **net src vs HEAD** | **−182** |
| WP4a state | −247 |
| **WP4b delta** | **+65** (S3 not met; see §8) |
| tests vs HEAD | −295 (WP4a −11 → WP4b −284) |

## 8. Deviations / not preservable

1. **S3 (net src ≤ 0 per segment) is +65.** WP4b's mandated additions are net-new behaviour with no code left to delete: the coordination prompt module (36, prompts-as-config), the hub actor spec (`_orchestrator_for`, runtime `orchestrator` argument and its fail-closed check, `actor_role`), the leaf rule (13), the `orchestration` validators. Prose was trimmed (comments/docstrings) to keep the residual at the substantive minimum; further reduction would delete substance.
2. **RED module 32 → 28 ids**, all from removing the `team/coordinator/collect` parametrizations (item E). No R-case became inexpressible.
3. **No durable `orchestration` label** on `DurableInteraction` (see §1): the mode is read from the admitted spec only; a label Control must never read was judged G-01 noise. If a restating label is wanted, it is the same plumbing as `protocol_mode`.
4. **`CoordinatorOutcome.coordinator_id` dropped** (not renamed): the producer is always the orchestrator; the enum/model names `COORDINATOR_SUMMARY` / `CoordinatorOutcome` / `ArbitrationStrategy.COORDINATOR` are kept as the aggregation vocabulary.
5. **Declared-recipe admission stays completion-gated** (WP4a baseline behaviour); the new declared-team test shows a decision-shaped output is never a decision, not that an out-of-order declared actor is refused at admission.
6. **Hub tools** = the node's tool pool (the existing rule for an actor without declared tools); the contract did not specify hub tooling.
7. **`AGENT_HANDOFF`** event kept for the hub's turns with detail `handoff: "orchestrator"` (method `orchestrator_handoff`); it is observability, not a control handoff.
8. **ADR numbering collision**: `90-decisions.md` holds two ADR-0013 entries (2026-06-18 harness correction, 2026-09-19 Centralized MAS); the accepted record carries a numbering note rather than a renumber (owner call).
9. Pre-existing wording outside the edited sections was left as-is: `40-orchestration.md` §6 "planner agent's `revise_plan`", §6 "Recursive child execution", and `96 §5` "递归两尺度" (that document's own two-scale concept).
10. `revise_plan adds member` test uses `WorkflowRevision` before the node runs: Control refuses to requeue an active node, so a roster change cannot land mid-interaction (matches the session-level `revise_plan → requeue → re-run` path).
