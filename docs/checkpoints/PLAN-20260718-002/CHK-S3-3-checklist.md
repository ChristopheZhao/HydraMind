# CHK-S3-3 — Control commit and bypass deletion

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S3-3",
  "title": "S3 control commit and bypass deletion",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q --tb=short <full suite with seven recorded baseline deselections>",
    "python -m ruff check src tests examples scripts",
    "PYTHONPATH=src python -m mypy --strict src",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-s3-propose-commit diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Scope

This checkpoint verifies WP3 only: C-06 commit binding, C-07 failure/repair
semantics, and the old-path deletion part of C-09. WP4 production acceptance,
accepted-head evidence, commit authorization, S4 durable MAS identity, and S5
outbox/reconciliation remain out of scope.

## Contract matrix

| Contract item | Result | Durable evidence |
|---|---|---|
| One node-episode commit | PASS | `SessionService.commit_execution_outcome` writes admitted outcome, `GateResult`, `TransitionAuthorization`, attempt/node/session state with one store put. Store-failure and stale-version tests prove zero pollution. |
| Exact gate binding | PASS | Episode subject binds session/node/execution/trace/outcome/proposal; cross-occurrence GateResult and policy drift reject before mutation. |
| Atomic gate decision | PASS | Stable decision id/time, same-input idempotency, same-id/different-content conflict, second-decision conflict, and store failure are covered. |
| Original proposal semantics | PASS | `APPROVE` executes the original COMPLETE, FAIL, or REQUEUE proposal; REVISE/REPLAN requeue without applying PlanDelta in Control. |
| Typed session terminal | PASS | Orchestration creates `SessionTransitionProposal`; Control validates exact workflow and ordered committed-node refs, produces a session-scoped GateResult, and commits proposal/result/authorization/summary/status once. |
| Session idempotency/round-trip | PASS | Stale workflow/ref, store failure, duplicate proposal, and SQLite restart preserve the expected evidence chain. |
| Old-path deletion | PASS | `control_apply.py`, `ApplyIntent*`, apply derivers/coercion, independent admission persistence, public direct node/session terminal mutators, and direct session completion are deleted or architecture-test forbidden. |
| Failure distinctions | PASS | Harness/tool/verifier failure, BLOCK, REQUIRES_DECISION, NOT_PROVEN, and explicit REQUEUE retain distinct outcomes; source failure text is not erased by generic gate text. |
| Repair cannot self-authorize | PASS | `prepare_gate_decision` preserves REPLAN and `repair_decision_for_delta` can only create REPLAN. An architecture invariant forbids the deleted approval predicate, legacy markers, and `DecisionAction.APPROVE` construction in production repair modules. |
| No adjacent-sprint expansion | PASS | No policy DSL, compatibility shim, child/delegation identity, outbox, reconciliation, observer retry state machine, or required-effect heuristic was added. |

## Validation evidence

- Focused repair/runtime and architecture matrix: `86 passed in 3.07s`.
- Raw full regression: `962 passed, 7 failed in 18.55s`; the failing nodeids
  are exactly the seven recorded implementation-base failures.
- Comparable full regression with those seven exact nodeids deselected:
  `962 passed, 7 deselected in 16.88s`.
- The seven deselections are the already-recorded S1 audit snapshot, two
  approved-process CLI cases, three P0 acceptance-script cases, and the Windows
  process-run newline case. WP3 introduced no additional deselection.
- Ruff: `All checks passed!` over `src tests examples scripts`.
- mypy strict: `Success: no issues found in 149 source files`.
- `git diff --check`: exit 0; output contains LF-to-CRLF working-copy warnings
  only.
- Implementation base / rollback: `d712e4c594fce9541ea0cd68490fd74d2a7371ae`.
- Worktree / branch:
  `D:\code\agent\framework\HydraMind-s3-propose-commit` /
  `codex/plan-20260718-002-s3`.
- Uncommitted non-checkpoint implementation manifest: 102 paths,
  SHA-256 `48ea26796f9df5f9a8f8eeb9f0e181ac916767df6b27a3bbee2ef95b45d06e92`.
  The digest is over sorted records of `content_sha256 + path`, with deleted
  paths represented explicitly.

## Independent review and bounded remediation

The first independent WP3 review returned `BLOCK`: production repair code still
contained two dormant REPLAN-to-APPROVE branches behind a predicate that always
returned false. That implementation was unreachable but retained an
authorization-laundering capability that one predicate edit could revive.

One owner-authorized, checkpoint-bounded manual remediation removed the
predicate, both branches, and both legacy markers. No gate standard, plan scope,
or adjacent-sprint contract changed. Revalidation passed and the same reviewer
returned `ACCEPT_FOR_WP3_CHECKPOINT`, confirming that repair can only replan and
that success requires a new execution, new evidence, and new GateResult.

Persistent review record:
`docs/checkpoints/PLAN-20260718-002/CHK-S3-3-independent-review.json`.
Final checkpoint verdict: `auto_fixed_pass`.

## Process note

The bundled gate CLI was invoked first. It requires
`docs/plans/PLAN_INDEX.json`, while HydraMind deliberately keeps its sole SDD
lifecycle source under ignored `dev-notes/plans/`. Creating the generic index
would establish a second lifecycle source and violate both repository and skill
ownership rules. This checklist and the gate JSON therefore follow the same
artifact schema manually, as earlier accepted HydraMind checkpoints do.
