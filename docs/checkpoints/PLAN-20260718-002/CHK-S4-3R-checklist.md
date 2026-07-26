# CHK-S4-3R — Child lease and committed-outcome recovery

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S4-3R",
  "title": "S4 child lease and committed-outcome recovery",
  "profile": "default",
  "allow_auto_fix": true,
  "max_auto_fix_rounds": 1,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q <WP3R heartbeat/UNKNOWN/reuse/raw-authority matrix>",
    "PYTHONPATH=src python -m pytest -q <full suite with seven accepted S3 baseline deselections>",
    "PYTHONPATH=src python -m pytest -q",
    "python -m ruff check .",
    "PYTHONPATH=src python -m mypy --strict src/hydramind",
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

This checkpoint consumes the bounded correction added after the first
`CHK-S4-A` independent review returned `REVISE`. It verifies only four existing
contract failures:

1. a live child Harness episode keeps the same Control turn claim alive;
2. expired child claims reuse S2B `EffectRequest.UNKNOWN`;
3. a fully committed child can be reused after outer-attempt crash without
   spawn/Harness/provider replay;
4. raw interaction success mutation surfaces are removed.

It does not add a scheduler, child status, provider lifecycle, child session,
queue/outbox, reconciliation, memory/observer convergence or live-provider
acceptance.

## Contract matrix

| Contract item | Result | Evidence |
|---|---|---|
| Child claim continuity | PASS | `AgentExecutionRuntime` runs the existing Control turn heartbeat beside the child Harness; heartbeat failure cancels the local child task and propagates failure. |
| S2B effect recovery | PASS | Expired child turn recovery changes that child execution's DISPATCHED effect/tool records to existing S2B UNKNOWN before the same single session-store put; SQLite reload retains both facts. |
| Committed child reuse | PASS | Reuse requires exact actor/Harness/request identity, complete outcome/digest/authorizing GateResult/message, old parent ABORTED and a fresh latest RUNNING parent. The committed turn is returned unchanged and Orchestration skips spawn. |
| SUBAGENT / TEAM coverage | PASS | Both production modes recover committed child results with zero additional provider side effects. |
| Conflict closure | PASS | Changed request and missing outcome/digest/Gate/message fail before effect and leave Control state unchanged. |
| Raw authority deletion | PASS | Public raw turn/message/outcome/complete/release success mutators are absent. TEAM completion is one Control mutation that consumes only fully gated child facts. |
| Late-success closure | PASS | First TEAM completion is bound to the current RUNNING parent and is rejected after session cancellation. Exact already-completed redelivery is read-only. |
| Minimality | PASS | No new durable type, aggregate, scheduler, provider state, outbox, child UNKNOWN or S5 capability was introduced. |

## Validation evidence

- Initial RED: five cases failed exactly at missing child-effect UNKNOWN,
  committed-child parent conflict, missing heartbeat, public raw mutators and
  TEAM/SUBAGENT replay.
- Final focused WP3R matrix: `44 passed in 1.94s`.
- Final comparable full regression:
  `991 passed, 7 deselected in 25.14s`.
- Final raw full regression:
  `991 passed, 7 failed in 24.47s`. The seven failures are the exact accepted
  S3 Windows/environment baseline set; no S4 failure is present.
- Ruff: `All checks passed!`.
- mypy strict: `Success: no issues found in 148 source files`.
- Base ancestry and `git diff --check`: exit 0; only LF-to-CRLF working-copy
  warnings.
- Independent owner-boundary review: PASS before and after the final C14
  current-parent/cancel binding.

## Process note

The bundled gate CLI is not usable for this repository because it requires
`/bin/bash` and a second `docs/plans/PLAN_INDEX.json` truth source. This file
uses the same schema-compatible manual format as CHK-S4-0 through CHK-S4-3.

Final checkpoint verdict: `pass`.
