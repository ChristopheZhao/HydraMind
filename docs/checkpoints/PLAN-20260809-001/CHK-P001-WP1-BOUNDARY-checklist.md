# CHK-P001-WP1-BOUNDARY — Planner / vote / tie / capability boundary honesty

<!-- checkpoint-gatekeeper:spec
{"plan_id":"PLAN-20260809-001","checkpoint":"CHK-P001-WP1-BOUNDARY","profile":"default","allow_auto_fix":false,"max_auto_fix_rounds":0,"validation_commands":["see gate.json attempts[0]"],"auto_fix_commands":[],"user_confirmation_triggers":["NEEDS_USER_CONFIRMATION","SCOPE_CHANGE_REQUIRED"]}
-->

| Item | Result | Evidence |
|---|---|---|
| R-09 ×2, R-11 ×5 RED → GREEN without weakening | PASS | xfail removed; assertions kept or strengthened |
| R-01..R-08 remain exact RED | PASS | `--runxfail` fails exactly those 16 ids |
| A model-output-only boundary honoured | PASS | planning_contracts defaults kept; static config untouched |
| B/C Control untouched | PASS | control/ diff empty |
| D no Debate behavior added; DP guardrail intact | PASS | capability/scheduler/contracts deletions only |
| Existing-test modifications justified | PASS | ledger in evidence §5, reviewed |
| src whitelist | PASS (1 accepted deviation) | kernel/__init__.py export-only |
| Full suite / Ruff / mypy | PASS | 1458 passed, 16 xfailed; clean |
| Independent review artifact | PASS | CHK-P001-WP1-BOUNDARY-independent.md |

Final checkpoint verdict: `pass`. Next scope: WP2 contract drafting only.
