# CHK-P002-WP0-RED checklist

- Repository under verification: D:/code/agent/framework/HydraMind-plan-20260809-002-truth
- Source baseline: 463822168d8b92716725934f8082d893793dc86d
- Contract: dev-notes/plans/PLAN-20260809-002-contract.md (main local planning SoT)
- Default verification profile; not final acceptance or claim of repaired production.
- Commands run with PYTHONPATH=src;. and PYTHONDONTWRITEBYTECODE=1 in the isolated tree.

## Required checks

- [x] Real provider → Harness → Control false-success and tool effect traces; malformed HTTP-body RESPONSE classification.
- [x] Committed child → aggregate source binding failures; first/replay full session equality; real team SQLite restart with zero new Agent calls.
- [x] initial/revise cumulative cap 0/1/2; typed retryability/cancellation and combined repair+retry bounds.
- [x] Static file/direct Orchestrator/queued goal/goal revision missing-producer RED; actual configured producer positives.
- [x] 99 original focused tests pass, including S4 and PLAN-003.
- [x] Ruff/diff check clean; production source unchanged.
- [x] No new durable field justified; architecture keeps Agent decisions separate from validation.

## Explicit follow-through

WP3 must add exact storage-only SessionService create/static revision and incomplete-stack/restart checks; the shared admission call map is not represented as those tests already running.
WP0 does not declare production repaired. WP1 is the only next implementation slice. PLAN-001, Debate, commit and push remain outside authority.

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260809-002",
  "checkpoint": "CHK-P002-WP0-RED",
  "title": "WP0 executable RED and reusable truth substrate",
  "profile": "default",
  "acceptance_target": "Evidence correctness and bounded repair scope, not production fixes",
  "required_evidence": [
    "74 assertion-level RED and 26 positive controls",
    "99 focused regressions",
    "Source unchanged, exact baseline and test hashes",
    "Agent-first owner matrix and zero new durable field conclusion"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m pytest tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_proof_truth.py -q --tb=line -p no:cacheprovider",
    "D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m pytest tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_proof_truth.py -q --tb=line -p no:cacheprovider --runxfail",
    "D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -m ruff check --no-cache tests/contract/test_plan002_provider_truth.py tests/contract/test_plan002_outcome_truth.py tests/contract/test_plan002_planner_truth.py tests/contract/test_plan002_proof_truth.py",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth diff --check",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-002-truth status --porcelain -- src"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "SCOPE_CHANGE_REQUIRED",
    "DURABLE_INCREMENT_REQUIRED",
    "AGENT_OWNER_CHANGE_REQUIRED"
  ]
}
-->

