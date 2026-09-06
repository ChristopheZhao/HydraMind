# WP1 supplemental independent review — response decoder classification

- Reviewer: p002_acceptance_review, independent of implementation
- Reproduced by: main agent, 2026-09-05 04:06 UTC
- Contract gap: received malformed response is RESPONSE / retryable=False; current decoder
  limit exceptions escape to generic TRANSPORT / retryable=True mapping.
- Location: src/hydramind/harness/openai_compatible.py, json.loads exception boundary.
- Scope: existing provider contract; no new FSM or failure category.

Initial focused provider checks were green (141 cases); these two missing decode cases
invalidate complete WP1 closure until supplemental repair and independent revalidation.
The WP1 gate preserves the original successful run and records this failing semantic check.

## Exact read-only probe

Run in D:/code/agent/framework/HydraMind-plan-20260809-002-truth with
PYTHONPATH=src;. and PYTHONDONTWRITEBYTECODE=1. Interpreter:
D:/code/agent/framework/HydraMind/.venv-wp2/Scripts/python.exe -c (following Python).
Only urlopen is replaced; the default transport, route, provider and failure mapping are real.
No network access or files are written.

```python
import asyncio, io
from unittest.mock import patch
import hydramind
from hydramind.harness import Message, MessageRole, ProviderInvocationError
from hydramind.harness.openai_compatible import OpenAICompatibleProvider
from hydramind.harness.routing import ModelRouter
print(hydramind.__file__)
async def main():
    for label, body in [
        ('integer_decode_limit', b'{"choices":[],"usage":{"prompt_tokens":' + b'9' * 5000 + b'}}'),
        ('nested_decode_limit', b'[' * 2000 + b'0' + b']' * 2000),
    ]:
        provider = OpenAICompatibleProvider(router=ModelRouter.from_env({'GLM_API_KEY':'synthetic-only'}))
        with patch('hydramind.harness.openai_compatible.urllib.request.urlopen', return_value=io.BytesIO(body)):
            try:
                await provider.complete([Message(role=MessageRole.USER,content='work')], role='executor')
            except ProviderInvocationError as exc:
                print(label, exc.failure.kind.value, exc.failure.retryable, type(exc.__cause__).__name__)
asyncio.run(main())
```

Observed: `integer_decode_limit transport True ValueError` and
`nested_decode_limit transport True RecursionError`. Expected: both `response False`.
This finding concerns classification/retry truth, not an additional false-success claim.

## Resolution and independent revalidation

The planner executor (not this reviewer) made one bounded change: catch ValueError and
RecursionError only around json.loads. Six added cases include two real decode failures,
two full-episode zero-COMPLETE controls and two unchanged transport-category controls.
The existing fixed diagnostic and RESPONSE/non-retryable projection are reused.

Main rerun: provider 147 passed in 1.46s. The original independent reviewer reran the
identical probes: both now return `response False _ResponseDecodeError`; provider checks
147 passed in 1.48s. Reviewer states the P2 finding is closed and no WP1 gap remains.
This is supplemental default-profile evidence, not the later whole-plan acceptance.
