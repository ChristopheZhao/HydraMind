# CHK-S4-2 — Recursive child Harness and Gate

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S4-2",
  "title": "S4 recursive child Harness and Gate",
  "profile": "default",
  "allow_auto_fix": true,
  "max_auto_fix_rounds": 1,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q <S4 child admission/commit, both-Harness, production, architecture and SQLite matrix>",
    "PYTHONPATH=src python -m pytest -q <full suite with seven accepted baseline and one exact WP3 resume deselection>",
    "python -m ruff check src tests examples scripts",
    "PYTHONPATH=src python -m mypy --strict src",
    "git merge-base --is-ancestor 3811be67f5028a964b30911653a04a795d91ae20 HEAD",
    "git diff --check"
  ],
  "auto_fix_commands": [
    "python -m ruff check --fix <reported files>",
    "apply the single reported local type annotation and re-run mypy"
  ],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Scope

This checkpoint verifies WP2 only: SUBAGENT and TEAM children recursively use
the selected `ExecutionHarness`; their complete outcome/evidence is evaluated
through a child-bound `GateResult` and committed by Control; provider-handle
and member-owned model/tool loops are removed.

Expired-claim resume/rebinding and final cancel/claim closure remain WP3.
Queue/outbox, observer/memory convergence, live providers, provider expansion,
new scheduling and external effect reconciliation remain out of scope.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| Real parent binding | PASS | Admission requires the current RUNNING parent attempt on the same node and selected Harness before any child fact/effect. |
| Recursive Harness | PASS | Both SUBAGENT and TEAM call the selected child `ExecutionHarness.run_episode`; default and explicit-submit Harnesses share the same typed boundary. |
| Complete child evidence | PASS | Each durable child turn retains its own model/tool evidence and complete `ExecutionEpisodeOutcome`; outer TEAM evidence no longer duplicates child occurrences. |
| Gate authority | PASS | Control evaluates the persisted child-turn policy and validates the immutable `GateResult` against the exact child occurrence/outcome. |
| Atomic completion | PASS | Child outcome, digest, GateResult, authoritative message, turn terminal state and lease release use one `SessionStore.put`. |
| Tool-effect reuse | PASS | Child effects retain child execution identity while using the existing parent node attempt's S2B effect ledger; no parallel ledger exists. |
| Provider-loop deletion | PASS | `_ProviderSubagentHandle`, `SubagentHandle`, `collaboration_member_strategy.py` and its tests are removed; spawn returns only an ephemeral admitted-child descriptor. |
| Orchestration boundary | PASS | Orchestration still owns routing, topology scheduling and spawn timing; it writes no durable state and creates no authorization. |
| Task-gate boundary | PASS | Child turns use the persisted built-in execution-integrity/no-gate policy; the outer node alone retains task verification and workflow gate policy. |
| Minimality | PASS | No child session, provider FSM, scheduler, queue/outbox, raw recorder authority, observer/memory convergence or S5 abstraction was added. |

## Validation evidence

- Core WP2 matrix: `45 passed in 1.45s`.
- Broader Control/Harness/architecture/SQLite matrix:
  `297 passed in 6.04s`.
- Migrated spawn/event/member contracts: `44 passed in 0.78s`.
- Comparable full regression: `976 passed, 8 deselected in 28.76s`.
  Seven deselections are the accepted S3 baseline; the only S4 deselection is
  the exact WP3 expired-turn resume test.
- Ruff: `All checks passed!`.
- mypy strict: `Success: no issues found in 148 source files`.
- Base ancestry and `git diff --check`: exit 0; only LF-to-CRLF warnings.
- Detailed owner-boundary review:
  `docs/checkpoints/PLAN-20260718-002/CHK-S4-2-recursive-child-harness-and-gate.md`.

## Bounded remediation

One checkpoint-bounded remediation round removed a stale test import and added
the explicit variadic tuple annotation reported by mypy. Revalidation passed;
no architecture, scope or gate standard changed.

## Process note

The bundled gate CLI cannot run this repository's checkpoint: it hardcodes
`/bin/bash` (not present in this Windows environment) and requires
`docs/plans/PLAN_INDEX.json`, while HydraMind's sole SDD plan truth is the
gitignored `dev-notes/plans/` tree. Creating a second plan index would violate
the project boundary. This artifact therefore uses the same schema-compatible
manual format as CHK-S4-0 and CHK-S4-1, with commands executed directly in the
authorized worktree.

Final checkpoint verdict: `auto_fixed_pass`.
