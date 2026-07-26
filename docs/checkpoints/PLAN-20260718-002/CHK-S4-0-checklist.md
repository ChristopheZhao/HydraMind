# CHK-S4-0 — Production child trajectory and reuse boundary

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S4-0",
  "title": "S4 production child trajectory and reuse boundary",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "git merge-base --is-ancestor 3811be67f5028a964b30911653a04a795d91ae20 HEAD",
    "PYTHONPATH=src python -m pytest --collect-only -q tests/orchestration/test_s4_owner_boundary_red.py",
    "PYTHONPATH=src python -m pytest -q tests/control/test_durable_interaction.py tests/control/test_interaction_turn_lease.py tests/orchestration/test_collaboration.py",
    "python -m ruff check tests/orchestration/test_s4_owner_boundary_red.py",
    "git status --short -- src",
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

This checkpoint closes WP0 only. It verifies the accepted implementation base,
the production SUBAGENT and TEAM child trajectories, the five concrete failure
windows, and the reuse-first type decision before any production implementation
begins.

WP1 pre-effect admission, WP2 post-effect child commit, provider-loop deletion,
and all S5 work remain out of scope. A passing verdict authorizes phase
progression; it does not claim that the five RED conditions have been fixed.

## Contract matrix

| Contract item | Result | Durable evidence |
|---|---|---|
| Exact implementation base | PASS | The isolated worktree is on `codex/plan-20260718-002-s4`; `3811be67f5028a964b30911653a04a795d91ae20` is an ancestor of `HEAD`, which remains that exact commit. |
| Production trajectory inventory | PASS | `CHK-S4-0-production-child-trajectory-and-reuse.md` traces both production entry paths through their first model side effect and post-effect persistence. |
| Single root cause | PASS | Both paths permit a child provider effect before a Control-owned durable occurrence/attempt/turn/lease has been admitted. |
| Failure-window reproduction | PASS | Five focused RED tests reproduce provider-handle ownership, pre-effect durability, identity-conflict, split-commit, and late-success-after-cancel defects. |
| Reuse-first design boundary | PASS | The inventory reuses and minimally generalizes `DurableInteraction`, `DurableTurn`, turn leases, `ExecutionHarness`, `ExecutionEpisodeOutcome`, `GateResult`, and the S3 Control commit rules. |
| Forbidden expansion excluded | PASS | No child `RuntimeSession`, provider-handle state machine, raw-recorder bypass, Orchestration ledger, queue/outbox, observer/memory convergence, scheduler policy, or provider expansion is proposed. |
| Production source untouched | PASS | `git status --short -- src` is empty; WP0 changes are limited to RED tests and checkpoint evidence. |

## Validation evidence

- Correctly pinned RED collection: `5 tests collected in 0.73s`.
- Intentional RED execution: `5 failed in 1.68s`.
  - provider-backed `_ProviderSubagentHandle` still owns a direct model loop;
  - TEAM's first provider effect has no prior durable turn/lease;
  - conflicting interaction identity does not fail closed;
  - an injected message write failure leaves a completed turn;
  - session cancellation still permits late interaction completion.
- Existing durable-interaction, lease, and collaboration baseline:
  `29 passed in 1.40s`.
- Ruff for the new RED module: `All checks passed!`.
- Exact-base ancestor check: exit 0.
- Production-source status check: empty.
- `git diff --check`: exit 0.
- Worktree / branch:
  `D:\code\agent\framework\HydraMind-s4-control-owned-mas` /
  `codex/plan-20260718-002-s4`.
- Implementation base / rollback point:
  `3811be67f5028a964b30911653a04a795d91ae20`.

## Agentic MAS boundary review

The review verdict is `ROOT_CAUSE_FIX_REQUIRED`. The current production path is
not accepted as a native durable MAS path because child provider effects can
precede Control admission. The bounded S4 correction is to make Control admit
the reusable child occurrence/attempt/turn/lease before spawn or model/tool
execution, then run the child through `ExecutionHarness -> GateResult -> Control
commit`. Orchestration retains only routing, coordination, and spawn timing.

The review explicitly rejects solving the symptom with another provider handle,
recorder, durable Orchestration ledger, or parallel aggregate family.

## Process note

The bundled gate CLI was invoked first. It requires
`docs/plans/PLAN_INDEX.json`, while HydraMind deliberately keeps its sole SDD
lifecycle source under ignored `dev-notes/plans/`. Creating a generic plan index
would establish a second source of truth. This checklist and its gate JSON
therefore use the same manual, schema-compatible format as the accepted S3
checkpoints.

Final checkpoint verdict: `pass`.
