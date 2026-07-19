# CHK-S2B-A — Effect-request identity acceptance

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S2B-A",
  "title": "S2B effect-request identity acceptance",
  "profile": "acceptance",
  "acceptance_target": "Close O-03 by establishing Control-owned effect-request identity and an occurrence-scoped explicit-redelivery seam without claiming S5 automatic reconciliation",
  "required_evidence": [
    "B-01 through B-08 semantic closure and negative trajectories",
    "Exact full-regression comparison against implementation base 86526d0",
    "Independent acceptance review",
    "B-09 accepted-head and rollback evidence before sprint closure"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    ".venv\\Scripts\\python.exe -m pytest -q tests/control/test_effect_request_identity.py tests/orchestration/test_effect_request_execution.py",
    ".venv\\Scripts\\ruff.exe check .",
    ".venv\\Scripts\\mypy.exe --strict src",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-s2b-effect-identity diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Scope

This is the final S2B acceptance checkpoint for O-03. It verifies the bounded
effect-request identity/lifecycle slice only. Automatic redelivery-context
production, reconciliation, compensation, and external exactly-once remain S5.

## Contract matrix

| Contract item | Result | Durable evidence |
|---|---|---|
| B-01 entry completeness | PASS | Production caller graph and old-path inventory in `CHK-S2B-0-inventory.md`; old fingerprint correctness paths removed. |
| B-02 identity separation | PASS | Typed request identity, raw intent digest, scope, and redacted projection in `control/effect_requests.py` and `control/models.py`. |
| B-03 dispatch ordering | PASS | Control persists PREPARED/DISPATCHED before handler; persistence-failure tests assert zero handler calls. |
| B-04 redelivery semantics | PASS | `EffectRequestRedeliveryRef` is occurrence-scoped by round and call index; provider id is assertion-only; cross-node and ghost execution paths fail closed. |
| B-05 result semantics | PASS | SUCCEEDED reuses only its own result; FAILED remains failed; UNKNOWN fails closed. |
| B-06 crash semantics | PASS | Expired DISPATCHED requests become durable UNKNOWN and survive store round-trip. |
| B-07 ownership closure | PASS | Only Control mutates request state; ToolRegistry and adapters do not own identity, dedupe, or recovery. |
| B-08 production/regression | PASS | Targeted tests 13/13; ruff and mypy strict pass; full suite has the exact seven base failures and no new failures. |
| B-09 evidence/rollback | PASS | Accepted implementation head `658cc76` directly descends from rollback/base `86526d0`; accepted-head validation and SHA-256 are persisted in `CHK-S2B-A-validation-output.txt`. |

## Gate decision

Implementation acceptance is positive and B-09 is closed at accepted head
`658cc76`. The full regression preserves the exact seven-failure baseline with
no new failures; targeted tests, ruff, mypy strict, and diff-check pass. No
further implementation remediation is admitted at this checkpoint.

## Process note

The bundled gate CLI was invoked first, as required by the skill, but it requires
`docs/plans/PLAN_INDEX.json`. HydraMind's repository contract instead makes
`dev-notes/plans/` the sole plan source and forbids creating the generic index.
These artifacts therefore follow the checkpoint schema manually without changing
the repository's plan ownership model.
