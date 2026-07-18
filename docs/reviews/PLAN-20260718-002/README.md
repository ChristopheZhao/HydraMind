# PLAN-20260718-002 S1 audit core

This directory is the tracked, fresh-clone-recoverable minimum audit core for
the architecture-correction plan. It is intentionally not a copy of the bulky
7/16 scratchpad evidence.

- `findings.json` is the canonical stable-ID ledger for the first correction
  cohort. Every entry records the base commit, current confidence/status,
  severity limit, owner layer, code anchors, and the sprint that owns the
  retained regression.
- `evidence-manifest.json` records provenance limits and SHA-256 digests for the
  tracked core.
- `scripts/check_s1_audit_core.py` is the fresh-clone probe. It validates the
  ledger schema, exact required ID set, artifact digests, and that the anchored
  commit exists in the repository.

Historical source disclosure: the original 2026-07-16 evidence was preserved
post hoc under a gitignored maintainer workspace. It is useful review evidence,
but is not repository-versioned proof of the original execution moment. This
tracked core therefore stores bounded conclusions and reproducible code/test
anchors; it does not upgrade session-level findings to independent confirmation.

Run from the repository root:

```text
uv run --extra dev python scripts/check_s1_audit_core.py
```

Expected exit semantics: `0` means this tracked audit core is internally
consistent and hash-valid. Any missing ID, digest mismatch, malformed ledger,
or missing Git anchor exits non-zero. It says nothing about whether S2-S5 root
fixes are complete.
