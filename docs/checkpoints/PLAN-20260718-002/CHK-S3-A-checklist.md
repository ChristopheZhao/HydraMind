# CHK-S3-A — Typed propose-vs-commit acceptance

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S3-A",
  "title": "S3 typed propose-vs-commit acceptance",
  "profile": "acceptance",
  "acceptance_target": "Close O-04 with one typed episode/session proposal -> verifier evidence -> GateResult -> Control commit chain, without bypasses or adjacent-sprint claims",
  "required_evidence": [
    "C-01 through C-10 contract mapping",
    "both Harness conformance and production goal/worker path evidence",
    "zero-pollution, GateDecision, session-terminal and SQLite negative evidence",
    "implementation base, candidate head, rollback point, diff and SHA-256",
    "full regression, ruff, mypy and diff-check results",
    "independent acceptance review verdict",
    "declared S4/S5 and Class 4/5 scope boundary"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q <seven exact recorded baseline deselections>",
    "PYTHONPATH=src python -m pytest -q tests/orchestration/test_execution_harness.py tests/orchestration/test_agent.py tests/orchestration/test_goal_driven_runtime.py tests/orchestration/test_goal_repair_runtime.py tests/control/test_sqlite_session_store.py tests/runtime/test_runtime_control.py tests/runtime/test_worker_host.py tests/contract/test_architecture_invariants.py",
    "python -m ruff check src tests examples scripts",
    "PYTHONPATH=src python -m mypy --strict src",
    "git -c safe.directory=D:/code/agent/framework/HydraMind-s3-propose-commit diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "ACCEPTED_HEAD_REQUIRED",
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Acceptance state

- Semantic implementation candidate: complete for C-01 through C-09.
- WP3 checkpoint: `CHK-S3-3=auto_fixed_pass`.
- Validation: 205-path-focused tests, 4 exact two-Harness conformance cases,
  complete comparable regression, ruff, mypy strict, and diff-check pass.
- Candidate snapshot: 102 non-checkpoint paths with SHA-256 manifest.
- Git state: implementation commit
  `5d77882b33e49d8b9b81dae5a56862f8fee71a50` exists directly on the S2B
  accepted base; accepted tree and base-to-head diff digest are recorded.
- Independent review: C-01 through C-10 accepted.
- Formal gate verdict: `pass`.

## Contract mapping

| Contract | Candidate result | Evidence |
|---|---|---|
| C-01 entry completeness | PASS | `CHK-S3-0-inventory.md` covers both Harnesses, exceptions, orchestrators, worker/goal assembly, Control/Gate/SessionService and old mutation paths. |
| C-02 outcome preservation | PASS | Complete `ExecutionEpisodeOutcome` reaches Control through control-owned episode contracts; no report-only projection remains. |
| C-03 admission/zero pollution | PASS | Occurrence digest, proposal cardinality, session/node/execution/harness/lease binding and stale/conflict rejection are tested before mutation. |
| C-04 verifier provenance | PASS | Typed proof status, evaluator/profile/task contract and semantic model provenance are control-owned and fail closed when incomplete. |
| C-05 GateResult authority | PASS | One immutable proposal-bound result preserves all evaluator evidence and applies halt-wins without implicit pass. |
| C-06 commit binding | PASS | Node outcome, GateDecision and session terminal each commit typed authorization and consequence in one store put. |
| C-07 failure/repair | PASS | Failure kinds remain distinct; repair cannot construct APPROVE and must obtain fresh execution/evidence/GateResult. |
| C-08 effect linkage | PASS | S2B request history remains authoritative; failure/unknown/mismatch fail closed while valid retry history remains evaluable. |
| C-09 production convergence | PASS | Both Harnesses share the same admission envelope; goal/worker paths use the same Control chain; old apply/direct terminal paths are deleted and invariant-guarded. |
| C-10 evidence/rollback | PASS | Accepted implementation head `5d77882`, tree `4326203`, rollback/base `d712e4c`, accepted diff SHA-256 and accepted-head validation are recorded and independently accepted. |

## Stop rule

WP4 is evidence-only. It must not add production behavior to make acceptance
easier. A missing accepted head is an operator-controlled Git boundary, not
permission to create a compatibility path, weaken C-10, or start S4/S5.

The owner-authorized implementation commit has been created and independently
accepted. Checkpoint artifacts remain a separate evidence commit; S4/S5 remain
outside this sprint.
