# CHK-P001-WP4C-VOTE — Main-side independent verification

- Date: 2026-09-27T14:00:28Z; Reviewer: main session (non-executor), WSL, main venv with `PYTHONPATH=<worktree>/src`.
- Worktree: `HydraMind-plan-20260809-001-wp0r` @ `d79937a` + uncommitted WP4a/WP4b/WP4c.

| Check | Executor | Independent | Match |
|---|---|---|---|
| RED module plain / `--runxfail` | 27 / 27 | 27 / 27 | yes |
| coordination 59 · wp2b 9 · invariants 17 · mas · protocol_outcomes | — | 117 passed | yes |
| Ruff / mypy --strict / diff --check | clean / 150 / clean | same | yes |
| `grep -rn -i vote src` | 6 hits: 3 enum values + 3 docstring/comment lines | same 6, all naming/rejection context | yes |
| tally / ballot / tied_options / electorate / majority residue | none beyond enum | only the two docstring lines describing the deletion | yes |
| Executed envelope | modes {team}; pairs {(team,broadcast),(team,pipeline)}; aggregations {collect, coordinator_summary}; arbitrations {coordinator, none} | same | yes |
| Out-of-scope dirs vs main | untouched | 0 diff | yes |
| Net src vs HEAD | −530 | tracked −1002 + untracked 472 = −530 | yes |

Semantic gate predicate (contract WP4c item 5): no vote-specific logic remains outside enum values and named rejection — PASS. Declared recipes are now exactly TEAM/BROADCAST and TEAM/PIPELINE; autonomous is the orchestrator hub. Docs: ADR-0013 consequences updated; 40 §7 recipe list; README. Recommend `pass`; acceptance v3 on the frozen tree (snapshot 61 files taken).
