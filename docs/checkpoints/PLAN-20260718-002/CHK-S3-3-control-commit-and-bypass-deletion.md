# CHK-S3-3 — Control commit and bypass deletion

- Plan: `PLAN-20260718-002-S3`
- Checkpoint: `CHK-S3-3 control-commit-and-bypass-deletion`
- Base / rollback: `d712e4c594fce9541ea0cd68490fd74d2a7371ae`
- Worktree / branch: `HydraMind-s3-propose-commit` /
  `codex/plan-20260718-002-s3`
- Scope: WP3 only
- Gate checklist: `CHK-S3-3-checklist.md`
- Machine verdict: `CHK-S3-3-gate.json`

## Architectural result

WP3 removes the generic apply path and leaves three explicit production
transitions:

1. Harness episode outcome → GateResult → atomic node/session consequence.
2. External GateDecision → original halted proposal → atomic consequence.
3. Orchestrator DAG-exhaustion proposal → session GateResult → atomic terminal
   session consequence.

`TransitionAuthorization` records the immutable binding used by a commit. It
does not select transitions, own policy, or create another durable lifecycle.
Workflow revision remains a separate typed operation.

The first independent review found one dormant repair bypass: two
REPLAN-to-APPROVE branches remained structurally present behind a predicate that
always returned false. WP3 removed that capability rather than preserving a
disabled compatibility branch. Repair now only requests REPLAN; the failed
node can succeed only after a new execution produces new evidence and a new
GateResult.

## Negative evidence

The checkpoint directly exercises:

- session-version drift between gate evaluation and commit;
- foreign/cross-occurrence GateResult;
- same outcome replay and conflicting outcome reuse;
- store failure during outcome, gate-decision, and session-terminal commits;
- same gate decision replay, same-id/different-content, and a second decision;
- APPROVE of original FAIL and REQUEUE proposals;
- stale workflow and forged committed-node references;
- duplicate session proposal and SQLite restart preservation;
- missing gate/evaluator/provenance and non-authorizing proof states;
- architecture/public-API rejection of removed direct/coercion paths.
- non-empty PlanDelta remaining REPLAN, plus an architecture guard that forbids
  automatic approval construction or legacy replan-approval markers in repair
  modules.

## Scope audit

No S4 child/delegation/turn identity and no S5 outbox, reconciliation,
projection retry, distributed transaction, or crash compensation was added.
Events remain post-commit projections; their durable delivery is explicitly
deferred to S5.

WP4 may only package and independently re-check existing S3 evidence. It must
not add a new Control path or repair adjacent-sprint concerns locally.

## Checkpoint verdict

- Initial independent review: `BLOCK`.
- Bounded remediation: delete the dormant REPLAN-to-APPROVE capability; add
  direct and architectural regression guards.
- Revalidation: `86 passed`; full comparable regression `962 passed /
  7 deselected`; ruff, mypy strict (149 files), and diff-check pass.
- Independent re-review: `ACCEPT_FOR_WP3_CHECKPOINT`.
- Final verdict: `auto_fixed_pass`.
- Review record: `CHK-S3-3-independent-review.json`.
