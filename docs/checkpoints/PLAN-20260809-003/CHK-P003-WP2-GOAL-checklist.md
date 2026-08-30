# CHK-P003-WP2-GOAL — Admitted goal profile and authoritative cache binding

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260809-003",
  "checkpoint": "CHK-P003-WP2-GOAL",
  "title": "WP2 admitted goal profile and authoritative cache binding",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q tests/runtime/test_execution_sot_wp0_red.py tests/runtime/test_goal_execution_binding.py tests/orchestration/test_goal_repair_runtime.py",
    "PYTHONPATH=src python -m pytest -q --runxfail tests/runtime/test_execution_sot_wp0_red.py",
    "PYTHONPATH=src python -m pytest -q <PLAN-003 impact matrix>",
    "PYTHONPATH=src python -m ruff check src tests",
    "PYTHONPATH=src python -m mypy --strict src/hydramind",
    "git diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Scope

This default-profile checkpoint closes PLAN-003 WP2 only: R-03 explicit worker
profile mismatch, R-04 restart/default drift, and R-05 stale goal-agent cache.
It reuses the single WP1 `effective_execution_profile` field and authorizes no
additional durable state, PLAN-002/PLAN-001 work, Debate, commit, or push.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| R-03 worker mismatch | PASS | Public queued goal worker returns typed `GoalExecutionBindingError`/`NACK_RETRY` before bundle/provider/durable effects; full session equality is preserved. |
| R-04 omitted worker inputs | PASS | Worker reconstruction consumes admitted values; simulated future defaults cannot replace durable `4/1`. |
| R-05 cache revision | PASS | Cache lookup follows authoritative session read and binds session id + workflow digest + derived profile identity; Control revision rebuilds role B. |
| Complete admission | PASS | Goal creation durably records prompt identity, resolved memory values, tool rounds, and repair budget in the existing RuntimeSession snapshot. |
| Metadata authority removal | PASS | Production no longer writes, reads, merges, or falls back to `metadata.runtime_overrides`; creation rejects it as reserved. |
| Repair ordering | PASS | Binding validation precedes durable repair-budget reservation and Agent planner revision. |
| Agent ownership | PASS | Agent still produces goal plans, roles, revisions, and adaptive decisions; binding only matches, uses, or rejects admitted execution conditions. |
| Scope isolation | PASS | R-01/R-02/R-06/R-07/R-08 remain green; no new RuntimeSession field, registry, manifest, second SoT, queue semantic payload, provider FSM, or scheduler. |

## Validation evidence — 2026-08-30

- Focused WP2/default: `16 passed in 7.22s`.
- Explicit WP0 matrix with `--runxfail`: `9 passed in 6.95s`.
- Control/orchestration/queue/CLI/contract impact matrix: `327 passed in 31.80s`.
- Ruff: `All checks passed!`.
- Strict mypy: `Success: no issues found in 148 source files`.
- `git diff --check`: exit 0; only checkout line-ending notices.
- Checkpoint-gatekeeper bundled smoke: pass.
- Detailed executor evidence:
  `docs/checkpoints/PLAN-20260809-003/CHK-P003-WP2-GOAL-evidence.md`.

## Full-suite diagnostic

Full worktree pytest produced `1011 passed, 1 failed in 59.62s`. The sole failure
is `test_tracked_s1_audit_core_is_internally_valid`. The ordinary Windows/WSL
worktree view reports 15 unavailable Git anchors. With the read-only main Git
directory, both the worktree node and unchanged main node report the identical
12 historical manifest digest mismatches. This is an explicit pre-existing audit
baseline, not a waiver; PLAN-003 did not edit the audit test or data.

## Verdict

`pass`. Next scope is only the final `CHK-P003-BINDING` review.
