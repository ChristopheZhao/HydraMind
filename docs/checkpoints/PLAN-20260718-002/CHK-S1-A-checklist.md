# CHK-S1-A — Sprint 1 truth-surface acceptance

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260718-002",
  "checkpoint": "CHK-S1-A",
  "title": "Sprint 1 truth-surface acceptance",
  "profile": "acceptance",
  "acceptance_target": "Freeze false live/provider claims, preserve a fresh-clone audit core, and add bounded operational containment without entering Sprint 2 root fixes",
  "required_evidence": [
    "tracked 15-finding ledger and hash manifest",
    "fresh-clone audit probe",
    "live-truth and synthetic/replay negative tests",
    "Claude production-factory quarantine test",
    "typed provider failure and secret-safe projection tests",
    "finite queue delivery/dead-letter test",
    "ruff and mypy results",
    "full pytest result with base-source Windows comparison",
    "independent implementation acceptance review"
  ],
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "uv run --extra dev python scripts/check_s1_audit_core.py",
    "uv run --extra dev pytest -q tests/acceptance/test_live_acceptance_runner.py tests/contract/test_openai_compatible_backend.py tests/contract/test_s1_audit_core.py tests/observability/test_emitter_and_observers.py tests/observability/test_trace_artifacts.py tests/runtime/test_worker_host.py -k 'not goal_once and not approved_process'",
    "uv run --extra dev ruff check src tests scripts",
    "uv run --extra dev mypy --strict src",
    "uv run --extra dev pytest -q --tb=no",
    "git diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "owner authorization to create and start the separate Sprint 2 worktree/contract",
    "authorization and credentials for future paid live-agent/live-MAS proof"
  ]
}
-->

- [x] The tracked ledger contains all 15 required stable IDs, bounded severities, owner layers, evidence references, current code anchors, and later-sprint owners.
- [x] The audit manifest binds static artifacts, raw execution output, command/exit metadata, runner versions, Git anchor, and the independent acceptance verdict by SHA-256.
- [x] The probe validates the ledger, code-anchor existence, all execution records, raw-output hashes, and the independent acceptance artifact; tamper tests cover each evidence class.
- [x] Live acceptance has no callback/caller-label path, executes no Harness/provider/Control code, and cannot produce `PROVEN` before trusted provenance binding exists.
- [x] Replay providers, injected transports, nominal classes, and structurally complete synthetic outcomes remain `NOT_PROVEN`.
- [x] Claude aliases are rejected by the production factory and described as unsupported by README and CLI help.
- [x] Provider failures retain resolved vendor/status/retry semantics while logging/JSONL projections redact assignment and quoted/subkey JSON secrets without mutating in-process events.
- [x] Built-in runtime/CLI queue assembly defaults to three delivery attempts and dead-letter containment, explicitly not an F2/R10 root fix.
- [x] S1 targeted tests, ruff, mypy, audit probe, and `git diff --check` pass.
- [x] The six full-suite Windows failures match the same six failures on unchanged base source and are not counted as S1 passes.
- [x] Independent review reports zero code blockers; its two evidence preconditions are satisfied by manifest schema 2 and the extended probe.
- [x] No planner graph, tool-effect identity, Control commit, delegation, outbox, or observer-lifecycle root fix was pulled forward from S2–S5.

Lifecycle note: this checkpoint closes Sprint 1 only. It does not prove Class 4/5 live quality, complete the five-sprint plan, authorize Sprint 2, or commit the worktree.
