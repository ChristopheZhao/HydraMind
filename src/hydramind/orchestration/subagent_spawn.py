"""Orchestration-owned spawn timing for an admitted child episode."""

from __future__ import annotations

from dataclasses import dataclass

from hydramind.orchestration.execution_harness import (
    ExecutionHarnessCapabilities,
    ExecutionHarnessFeature,
    ProviderExecutionHarnessRuntime,
    SubagentSpawnRequest,
)


@dataclass(frozen=True)
class SpawnedSubagent:
    """Ephemeral spawned child identity; durable authority remains in Control."""

    id: str
    request: SubagentSpawnRequest


class SubagentSpawner:
    """Consume an admitted delegation request at Orchestration's spawn point."""

    def __init__(self, *, capabilities: ExecutionHarnessCapabilities) -> None:
        self._capabilities = capabilities

    @classmethod
    def from_runtime(
        cls,
        runtime: ProviderExecutionHarnessRuntime,
    ) -> SubagentSpawner:
        return cls(capabilities=runtime.capabilities)

    async def spawn(
        self,
        request: SubagentSpawnRequest,
        *,
        child_id: str,
        harness_name: str,
    ) -> SpawnedSubagent:
        """Instantiate one child episode value after Control admission."""

        self._capabilities.require(
            ExecutionHarnessFeature.SUBAGENTS,
            harness_name=harness_name,
            operation="spawn child episode",
        )
        return SpawnedSubagent(id=child_id, request=request)


__all__ = ["SpawnedSubagent", "SubagentSpawner"]
