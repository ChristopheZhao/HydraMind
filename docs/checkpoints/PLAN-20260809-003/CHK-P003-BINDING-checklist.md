# CHK-P003-BINDING — Final static and goal execution binding

<!-- checkpoint-gatekeeper:spec
{
  "plan_id": "PLAN-20260809-003",
  "checkpoint": "CHK-P003-BINDING",
  "title": "Final static and goal runtime execution SoT binding",
  "profile": "default",
  "allow_auto_fix": false,
  "max_auto_fix_rounds": 0,
  "validation_commands": [
    "PYTHONPATH=src python -m pytest -q tests/control/test_execution_profile.py tests/orchestration/test_prompts.py tests/runtime/test_static_execution_binding.py tests/runtime/test_goal_execution_binding.py tests/runtime/test_execution_sot_wp0_red.py tests/contract/test_architecture_invariants.py tests/contract/test_public_api_snapshot.py",
    "PYTHONPATH=src python -m pytest -q <PLAN-003 impact matrix>",
    "PYTHONPATH=src python -m ruff check src tests",
    "PYTHONPATH=src python -m mypy --strict src/hydramind",
    "git diff --check"
  ],
  "auto_fix_commands": [],
  "user_confirmation_triggers": [
    "NEEDS_USER_CONFIRMATION",
    "SCOPE_CHANGE_REQUIRED"
  ]
}
-->

## Prerequisite gates

- `CHK-P003-WP0-RED`: pass.
- `CHK-P003-WP1-STATIC`: pass.
- `CHK-P003-WP2-GOAL`: pass.

## Final contract checks

- [x] Static workflow/prompt/direct-resume mismatches reject before effects.
- [x] Goal admission persists complete resolved profile in the RuntimeSession SoT.
- [x] Worker omission consumes admitted facts; explicit mismatch is typed retry.
- [x] Goal cache binds authoritative digest/profile and rebuilds after revision.
- [x] Auto-repair validates binding before durable budget/planner effects.
- [x] Control remains the only RuntimeSession writer.
- [x] Agent remains the owner of plan, roles, revision, and adaptive decisions.
- [x] Queue remains identity-only; ExecutionHarness/GateResult/atomic commit remain authoritative.
- [x] One new RuntimeSession field total; no second SoT or generalized platform.
- [x] PLAN-001, PLAN-002, and Debate boundaries remain untouched.

## Validation

- Final focused/architecture/public API: `104 passed in 30.76s`.
- Expanded impact: `327 passed in 31.80s`.
- WP0 matrix: `9 passed` normally and with `--runxfail`.
- Ruff/mypy/diff-check: pass.
- Full suite: `1011 passed, 1` explicitly reproduced historical S1 audit baseline.
- Agentic MAS review: root-cause fix; no ownership leak or protocol-driven planning.
- Detailed evidence:
  `docs/checkpoints/PLAN-20260809-003/CHK-P003-BINDING-evidence.md`.

## Verdict

`pass`. This permits plan/memory synchronization and owner confirmation only;
commit/push and successor-plan activation remain separate governance actions.
