"""One model call per orchestrator decision round, parsed strictly."""

from __future__ import annotations

from typing import Any

from hydramind.harness import InvocationResult, Message, MessageRole, ModelHint
from hydramind.harness.provider import ModelProvider
from hydramind.orchestration.planning_contracts import PlannerOutputError
from hydramind.orchestration.planning_payloads import (
    strict_json_object as _strict_json_object,
)

__all__ = ["PlannerJsonInvoker", "PlannerOutputError"]


class PlannerJsonInvoker:
    def __init__(
        self,
        provider: ModelProvider,
        *,
        system: str,
        role: str,
        model_hint: ModelHint,
        max_tokens: int | None,
    ) -> None:
        self._provider = provider
        self._system = system
        self._role = role
        self._model_hint = model_hint
        self._max_tokens = max_tokens

    async def invoke_json(self, prompt: str, record: dict[str, Any]) -> dict[str, Any]:
        """Call the model once; a provider error propagates, bad output is refused."""

        result = await self._provider.complete(
            [Message(role=MessageRole.USER, content=prompt)],
            system=self._system,
            role=self._role,
            model_hint=self._model_hint,
            max_tokens=self._max_tokens,
        )
        _record_usage(record, result)
        return _strict_json_object(result.content)


def _record_usage(record: dict[str, Any], result: InvocationResult) -> None:
    """Record provider usage into the operation's transient invocation record."""

    record["usage"] = result.usage.model_dump()
    record["model_id"] = result.model_id
