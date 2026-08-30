# CHK-P003-WP0-RED — Production RED and durable sufficiency

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260809-003",
  "checkpoint": "CHK-P003-WP0-RED",
  "title": "WP0 production RED and durable sufficiency",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest tests/runtime/test_execution_sot_wp0_red.py -q\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest tests/runtime/test_execution_sot_wp0_red.py -q --runxfail\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m pytest tests/orchestration/test_goal_driven_runtime.py::test_restarted_goal_agent_rejects_corrupted_authoritative_digest tests/orchestration/test_goal_session_state.py::test_goal_session_state_applies_delta_through_control_revision tests/runtime/test_queue_idempotency.py::test_duplicate_session_delivery_does_not_rerun_completed_node -q\"",
    "wsl.exe bash -lc \"cd /mnt/d/code/agent/framework/HydraMind-plan-20260809-003-wp0 && /mnt/d/code/agent/framework/HydraMind/.venv/bin/python -m ruff check tests/runtime/test_execution_sot_wp0_red.py\"",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-003-wp0 diff --check",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-plan-20260809-003-wp0 status --porcelain -- src"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Scope

This default-profile checkpoint closes PLAN-003 WP0 only. It verifies the
production call-path inventory, R-01 through R-08 executable evidence, the
minimum durable-sufficiency decision, and a zero-production-diff boundary.

A passing verdict permits only PLAN-003 WP1 minimum binding implementation.
It does not authorize WP2, PLAN-002, PLAN-001, Debate, commit, or push.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| Production entrypoints | PASS | Public static/goal queued APIs, SQLite restart paths, external Control revision, cross-runtime gate resume, and real `QueueExecutionHost` are exercised in `tests/runtime/test_execution_sot_wp0_red.py`. |
| R-01 through R-07 | PASS as WP0 RED | Default run records seven explicit xfails only after each forbidden trajectory is observed; `--runxfail` exposes exactly seven ordinary assertion failures. |
| R-08 negative guard | PASS | Delivery metadata cannot provide workflow, prompt, or runtime-profile semantics through the real host. |
| Reusable baseline | PASS | Goal digest rejection, Control workflow revision, and duplicate-delivery effect protection remain green. |
| Durable pollution coverage | PASS | Stable fingerprints include session/node status, attempts, lease metadata, gate result/decision identity, authorizations, tool/effect/interaction facts, and terminal transition identity. |
| Minimum durable gap | PASS | One typed immutable RuntimeSession effective execution profile is sufficient; no registry or second durable SoT is justified. |
| Production isolation | PASS | Tracked and untracked `src/` status is empty; `git diff --check` passes. |
| Forbidden expansion | PASS | No PLAN-001/002/Debate work, provider FSM, scheduler, manifest, registry, outbox, migration platform, second store, commit, or push. |

## Validation evidence

- Focused default: `2 passed, 7 xfailed in 12.29s`, exit 0.
- Explicit RED with `--runxfail`: exactly `7 failed, 2 passed in 12.31s`,
  exit 1. This non-zero exit is the required RED observation and is marked
  passed for this WP0 evidence gate only because all seven nodeids match the
  accepted R-01 through R-07 matrix.
- Ruff: `All checks passed!`.
- Reusable baseline: `3 passed in 6.47s`.
- `git diff --check`: exit 0.
- `src/` tracked/untracked status: empty.
- Evidence: `docs/checkpoints/PLAN-20260809-003/CHK-P003-WP0-RED-evidence.md`.

## Durable increment boundary

Existing workflow blueprint/digest, Control revision and SQLite CAS, attempts,
leases, recursive ExecutionHarness, GateResult, atomic Control commit, and
identity-only queue contracts are retained.

WP1 may add at most one typed immutable effective execution-profile value to
the existing RuntimeSession SoT. Its canonical identity is limited to the
RED-proven external prompt identity, episodic/agent memory enablement, memory
store kind/path, and resolved max_tool_rounds/max_auto_repairs. The profile
digest is derived from that value. No independently mutable digest ledger,
registry, manifest, migration layer, or second durable state is allowed.

## Agentic MAS boundary

Verdict: `root-cause architecture deviation / reusable substrate with invalid
resume boundary`. The binding remains a replay/admission mechanism around
Agent- or user-produced choices; it must not become a protocol that decides
planning, strategy, next actor, completion, or provider-result truth.

## Process note

The bundled gate CLI was invoked first. It cannot operate in this worktree
because WSL misresolves its Windows gitdir pointer and the CLI requires
`docs/plans/PLAN_INDEX.json`. HydraMind deliberately keeps its only plan SoT
under `dev-notes/plans/`; creating `docs/plans` would establish a second SoT.
This checklist and gate JSON therefore use the established manual,
schema-compatible fallback.

Final checkpoint verdict: `pass`.
