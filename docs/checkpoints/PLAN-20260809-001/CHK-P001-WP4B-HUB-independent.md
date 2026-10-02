# CHK-P001-WP4B-HUB — Main-side independent verification

- Date: 2026-09-27T00:19:45Z
- Reviewer: main session (non-executor), WSL, main venv with `PYTHONPATH=<worktree>/src`.
- Worktree: `HydraMind-plan-20260809-001-wp0r` @ `d79937a` + uncommitted WP4a (gated pass) + WP4b.

## Independent reruns

| Command | Executor | Independent | Match |
|---|---|---|---|
| RED module plain / `--runxfail` | 28 / 28 (32 → 28: the four removed ids are the collect-on-autonomous parametrizations removed by owner decision) | 28 / 28 | yes |
| coordination decision + wp2b + protocol-semantics invariants + architecture invariants | 59 + 9 + 20 + 80 | 168 passed | yes |
| Full suite | 1533 passed / 0 failed | 1533 passed (46s) | yes |
| Per-id collection diff vs WP4a (1536) | −22 / +19, all ledgered | removed 22 across 9 modules, added 19 across 9 modules, module-level counts match the evidence ledger | yes |
| Ruff / mypy --strict / diff --check | clean / 150 / clean | same | yes |
| `grep -rn coordinator_id src` | 0 | 0 | yes |
| `CollaborationTopology.COORDINATOR` | removed | enum value absent (only the string "coordinator" remains as a role label in tests/prompts) | yes |
| Out-of-scope files (harness, gating, planning.py, planning_invocation.py, agent.py, goal_agent.py, agent_invocation.py, agent_execution.py) | untouched | 0 diff | yes |
| Net src vs HEAD | −182 | tracked −657 + untracked 475 = −182 | yes |

## Design conformance (ADR, renumbered to ADR-0013 — see below)

- One hub: reserved `ORCHESTRATOR_ACTOR_ID = "orchestrator"` in `mas`, never a roster member; the hub turn is a child episode of the node execution with admission → Harness → Gate → atomic commit with the decision; `enabled_slots` emits the hub id from the admitted protocol, Control never reads it from a caller. PASS.
- Two modes, explicit: `CollaborationProtocol.orchestration: "declared" | "autonomous"`; planner payloads must state it (WP1 rule); YAML default `declared` is a documented user-recipe default, consistent with the accepted WP1 boundary. Validators: autonomous ⇒ team/broadcast/coordinator_summary; `protocol_semantics` dispatches on (orchestration, topology). PASS.
- Mode "recorded by Control": not duplicated as a label on `DurableInteraction`; read from the admitted `mas_team` at every admission and commit. The admitted blueprint is Control's record, and a label Control must never read would be a second source (the G-01 shape). ACCEPTED as satisfying the contract's intent.
- Leaf sub-agents: explicit rule in `SessionService.admit_child_execution` (a requesting parent that equals any durable turn's attempt id is a sub-agent → rejected, zero writes) + test. PASS.
- assign only to roster; roster grows only through an admitted `WorkflowRevision` (tests: non-roster rejected zero-writes; revision then admits). PASS.
- COLLECT on autonomous rejected by validator; support label and parametrizations removed. PASS (owner decision 2026-09-19).
- RED migration: hub = orchestrator episode, roster [A, B]; every remaining R-case assertion preserved; ledger in evidence §3. PASS.
- Docs: ADR Accepted with realized names; ADR-0007/0009 amendments; 00-overview sentence, ownership row and mechanism-vs-policy glossary; 40 §7/§7.1; 96 §6. Residual "planner agent's" wording in 40 §6 corrected by the reviewer; "Recursive child execution" in 40 §6 is the S4 harness term (admission → recursive child Harness) and is not a design element — left.

## Reviewer corrections applied (docs only)
- The new ADR collided with the existing ADR-0010/0011/0012 (harness correction; HarnessBackend retired). Renumbered to **ADR-0013** on every line added since `ad3b56e` in src/tests/docs, removed the executor's numbering note, and synced dev-notes (plan, WP4 contract, research notes) and the architecture artifact.

## Deviation requiring owner acknowledgement
- **S3 (net src line delta ≤ 0 per segment) not met for WP4b: +65** (built-in orchestrator prompt module 36 lines, hub scheduling spec, leaf rule, mode validators). Whole-WP4 net is −182 (WP4a −247). The additions are behaviour mandated by ADR-0013, not accumulation; nothing further to delete without removing mandated checks. Verdict below is `needs_user_confirmation` on this single item; all other done signals verified.

## Verdict input
Everything except S3 verified. Recommend owner accept the +65 as ADR-mandated; on acceptance the verdict becomes `pass` and acceptance v2 (snapshot, dual-environment baseline, independent review) starts on the frozen tree.
