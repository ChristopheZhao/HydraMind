# CHK-S4-1 — Pre-effect Control claim

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S4-1",
  "title": "S4 pre-effect Control claim",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q tests/control/test_child_execution_admission.py tests/orchestration/test_s4_owner_boundary_red.py -k 'child_admission or child_has_control_claim or conflicting_interaction_identity'",
    "PYTHONPATH=src python -m pytest -q <full suite with seven accepted baseline and three exact later-WP RED deselections>",
    "python -m ruff check src tests",
    "PYTHONPATH=src python -m mypy --strict src",
    "git merge-base --is-ancestor 3811be67f5028a964b30911653a04a795d91ae20 HEAD",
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

This checkpoint verifies WP1 only: one Control-owned child admission before
SUBAGENT/TEAM spawn and side effects, immutable binding conflicts, atomic store
failure, explicit lease recovery, and selected-Harness propagation.

Recursive child Harness execution, child GateResult/commit, split completion,
cancel/late-result closure, provider-loop deletion, and all S5 work are out of
scope.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| One pre-effect claim | PASS | Both production provider callbacks observe a persisted PENDING turn with attempt binding and live lease. |
| Control single writer | PASS | `SessionService.admit_child_execution` composes existing helpers and performs one `SessionStore.put`; Orchestration never mutates `RuntimeSession`. |
| Typed request binding | PASS | Control hashes the complete `SubagentSpawnRequest` JSON and stores its digest with actor, parent execution, and Harness identity. |
| Conflict-safe identity | PASS | Parent, actor, Harness, and request conflicts fail with zero session pollution. |
| Idempotent redelivery | PASS | Same occurrence/request/owner returns the stored claim without a session-version bump. |
| Atomic admission failure | PASS | Injected store failure leaves no interaction/turn/lease state. |
| Bounded recovery | PASS | A different execution cannot claim a live turn; explicit expired-lease recovery permits reclaim without rewriting original occurrence identity. |
| Production wiring | PASS | SUBAGENT and TEAM call admission before `SubagentSpawner.spawn`. |
| Agentic ownership | PASS | Orchestration retains routing/spawn timing; Control records supplied facts and chooses no actor, topology, strategy, or verdict. |
| Minimality | PASS | Existing interaction/turn/lease models were minimally generalized; no parallel aggregate, provider FSM, scheduler, outbox, observer, memory, live-provider, or S5 surface was added. |

## Validation evidence

- Focused: `11 passed, 3 deselected in 0.76s`.
- Comparable full regression: `973 passed, 10 deselected in 20.99s`.
- Ruff: `All checks passed!`.
- mypy strict: `Success: no issues found in 149 source files`.
- Base ancestry and `git diff --check`: exit 0.
- Detailed review:
  `docs/checkpoints/PLAN-20260718-002/CHK-S4-1-pre-effect-control-claim.md`.

## Process note

HydraMind's only SDD lifecycle source remains the ignored
`dev-notes/plans/` tree. The bundled gate CLI requires a separate
`docs/plans/PLAN_INDEX.json`; creating that would introduce a second plan source
of truth. This gate therefore follows the same manual schema-compatible format
as CHK-S3-3, CHK-S4-0, and earlier accepted project checkpoints.

Final checkpoint verdict: `pass`.
