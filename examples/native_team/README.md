# Native multi-agent pipeline example (offline replay / plumbing regression)

A runnable, medium-complexity multi-agent example: three declared sub-agent
leaves (`researcher → analyst → writer`) run as a pure DAG on the unified
session substrate and write a verified file artifact (`brief.md`) — reproducibly
and fully offline.

> **Evidence class: replay / plumbing — NOT live-agent or live-MAS acceptance.**
> This example runs on `--provider mock` + a recorded fixture
> (`MockProvider.from_fixture`). No live model decides anything, so it proves the
> *wiring*: declared DAG dependencies thread all committed ancestor outputs from
> Control facts, the writer emits an `artifact.write_text` tool call under the
> artifact root, and the runtime's verifier stack checks `brief.md`. Live-agent
> (Class 4) and live-MAS (Class 5) acceptance are separate credential-gated runs.

## What it does

Three explicit `execution_mode: subagent` leaves declare a **research → analysis
→ writing pipeline**, with `result_nodes: [researcher, analyst, writer]` so all
three committed business outputs appear in `summary_output`:

| node | role | reads | tools | produces |
| --- | --- | --- | --- | --- |
| `researcher` | researcher | task input | `[]` | findings |
| `analyst` | analyst | `researcher` committed output | `[]` | prioritized insights |
| `writer` | writer | `researcher` + `analyst` committed outputs | `[artifact.write_text]` | `brief.md` (verified) |

Only `writer` declares `expected_artifacts: [brief.md]` and owns the
`artifact.exists` mandatory proof.

## Run it (offline)

```bash
hydramind run examples/native_team/workflow.yaml \
  --provider mock \
  --mock-fixture examples/native_team/mock_fixture.json \
  --artifact-root /tmp/hm-native-team
cat /tmp/hm-native-team/brief.md
```

Regenerate the fixture after changing the workflow or prompts:

```bash
.venv/bin/python examples/native_team/generate_fixture.py
```
