# CHK-S4-3 — Bounded resume, cancel, and bypass deletion

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S4-3",
  "title": "S4 bounded resume, cancel, and bypass deletion",
  "profile": "default",
  "allow_auto_fix": true,
  "max_auto_fix_rounds": 1,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q <WP3 resume/conflict/cancel RED-to-GREEN cases>",
    "PYTHONPATH=src python -m pytest -q <S4 contract production, Harness, Control, SQLite and architecture matrix>",
    "PYTHONPATH=src python -m pytest -q <full suite with seven accepted S3 baseline deselections>",
    "python -m ruff check src tests examples scripts",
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

This checkpoint verifies WP3 only. A recovered, uncommitted child turn may be
claimed by a fresh valid parent execution without weakening its logical
actor/Harness/request identity. Session cancellation revokes outstanding child
turn leases in the same Control store mutation that persists cancellation, and
late child success remains rejected.

This checkpoint does not add retry scheduling, provider cancellation, child
`UNKNOWN`, queue/outbox, observer/memory convergence, live providers, provider
expansion or external effect reconciliation. It does not perform the final
independent `CHK-S4-A` acceptance.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| Recovery authorization | PASS | Rebinding requires the existing Control recovery marker at the exact turn index, PENDING status, cleared lease metadata and no admitted outcome, digest, GateResult or completion time. |
| Immutable child input | PASS | Recovered actor, selected Harness and canonical request digest must match exactly; changed request fails before spawn/model/tool effect and leaves the durable turn unchanged. |
| Fresh occurrence identity | PASS | Only the uncommitted turn's attempt id, parent execution id and trace are rebound to the latest RUNNING parent, then a fresh lease is persisted before effect. |
| Committed-child protection | PASS | COMPLETED or outcome-bearing turns cannot enter the recovery-rebind branch and cannot produce a second authoritative completion. |
| Cancel claim closure | PASS | `SessionStatus.CANCELLED`, parent execution lease removal and child turn lease removal are persisted by one `SessionService` store put. |
| Late-result closure | PASS | A child result returning after cancellation is rejected by Control; the turn stays non-completed and has no live claim. |
| SQLite durability | PASS | A cancelled session reloaded through a fresh `SqliteSessionStore` retains the PENDING turn while token, owner and expiry remain cleared. |
| Minimality | PASS | No new state enum, scheduler, provider handle, provider cancellation, child `UNKNOWN`, outbox or second Source of Truth was introduced. |

## Validation evidence

- RED before implementation: the positive resume, changed-request recovery and
  cancel-claim cases failed exactly at old trace binding / outstanding lease.
- Immediate GREEN: `3 passed in 0.85s`.
- Focused resume/cancel/admission/commit/SQLite matrix:
  `31 passed in 1.07s`.
- S4 contract production/Harness/Control/SQLite/architecture matrix:
  `237 passed in 7.25s`.
- Comparable full regression:
  `978 passed, 7 deselected in 27.53s`.
  All seven deselections are the accepted S3 Windows/environment baseline; no
  S4 test is deselected.
- Ruff: `All checks passed!`.
- mypy strict: `Success: no issues found in 148 source files`.
- Base ancestry and `git diff --check`: exit 0; only LF-to-CRLF working-copy
  warnings.
- Detailed owner-boundary review:
  `docs/checkpoints/PLAN-20260718-002/CHK-S4-3-bounded-resume-cancel-and-bypass-deletion.md`.

## Bounded remediation

No checkpoint auto-remediation round was required. The three failing cases were
the planned WP3 RED inputs and were closed by the bounded implementation before
checkpoint validation.

## Process note

The bundled gate CLI cannot run this repository's checkpoint: it hardcodes
`/bin/bash` (not present in this Windows environment) and requires
`docs/plans/PLAN_INDEX.json`, while HydraMind's sole SDD plan truth is the
gitignored `dev-notes/plans/` tree. Creating a second plan index would violate
the project boundary. This artifact therefore uses the same schema-compatible
manual format as CHK-S4-0 through CHK-S4-2, with commands executed directly in
the authorized worktree.

Final checkpoint verdict: `pass`.
