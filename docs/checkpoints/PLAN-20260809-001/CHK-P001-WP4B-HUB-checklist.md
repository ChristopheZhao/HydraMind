# CHK-P001-WP4B-HUB — Hub lift (ADR-0013)

<!-- checkpoint-gatekeeper:spec
{"plan_id":"PLAN-20260809-001","checkpoint":"CHK-P001-WP4B-HUB","profile":"default","allow_auto_fix":false,"max_auto_fix_rounds":0,"validation_commands":["see gate.json attempts[0]"],"auto_fix_commands":[],"user_confirmation_triggers":["NEEDS_USER_CONFIRMATION","SCOPE_CHANGE_REQUIRED"]}
-->

| Item | Result | Evidence |
|---|---|---|
| Orchestrator episode produces assign/conclude; hub id from admitted protocol | PASS | `ORCHESTRATOR_ACTOR_ID`; runtime hub turn |
| `coordinator_id` / COORDINATOR topology retired | PASS | grep 0; enum removed |
| Explicit mode field, dispatched by mas, read from admitted mas_team | PASS | `orchestration` field; validators |
| Leaf sub-agents: spawn rejected at admission | PASS | `admit_child_execution` rule + test |
| assign only to admitted roster; growth via revision | PASS | tests |
| COLLECT-on-autonomous removed | PASS | validator + label removal |
| RED migration, assertions preserved | PASS | 28/28; ledger |
| Docs: ADR-0013 Accepted, 0007/0009 amended, overview/40/96 | PASS (reviewer renumbered) | worktree docs |
| Full suite / static | PASS | 1533; clean |
| S3 per-segment net lines ≤ 0 | NOT MET (+65) — accepted by owner 2026-09-27 | ADR-0013-mandated additions; rule retired in favor of semantic predicates |

Final checkpoint verdict: `pass` (S3 deviation accepted by owner). Next scope: acceptance v2.
