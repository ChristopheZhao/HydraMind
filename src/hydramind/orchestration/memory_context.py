"""Opt-in memory context projection for planning and execution prompts."""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from hydramind.memory import (
    MemoryEntry,
    MemoryOrigin,
    MemoryOriginKind,
    MemoryScope,
    MemoryStore,
)

_MAX_EXCLUSIONS = 100


class MemoryContextQuery(BaseModel):
    """One explicit memory scan request."""

    model_config = ConfigDict(frozen=True)

    scope: MemoryScope
    scope_id: str
    key_prefix: str | None = None
    limit: int = Field(default=5, ge=1, le=50)
    unattributed: Literal["business"] | None = None


class MemoryContextPolicy(BaseModel):
    """Caller opt-in policy for prompt memory context."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    queries: tuple[MemoryContextQuery, ...] = ()
    max_entries: int = Field(default=8, ge=1, le=100)


class MemoryContextRequest(BaseModel):
    """Runtime request passed to a memory-context retriever."""

    model_config = ConfigDict(frozen=True)

    policy: MemoryContextPolicy
    purpose: str
    workflow_name: str | None = None
    session_id: str | None = None
    node_key: str | None = None
    goal_objective: str | None = None
    current_plan_name: str | None = None
    feedback_refs: tuple[str, ...] = ()


class MemoryContextEntry(BaseModel):
    """One retrieval candidate with its producer's source binding."""

    model_config = ConfigDict(frozen=True)

    scope: MemoryScope
    scope_id: str
    key: str
    value: Any
    evidence_ref: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    origin: MemoryOrigin | None = None


class MemoryContextExclusion(BaseModel):
    """Bounded input-selection diagnostic; never carries excluded content."""

    model_config = ConfigDict(frozen=True)

    evidence_ref: str
    reason_code: Literal[
        "observation_message", "communication_requires_control", "origin_unbound",
        "outside_query",
    ]


class MemoryContext(BaseModel):
    """Projected prompt context with stable evidence references."""

    model_config = ConfigDict(frozen=True)

    purpose: str
    entries: tuple[MemoryContextEntry, ...] = ()
    exclusions: tuple[MemoryContextExclusion, ...] = Field(
        default=(), max_length=_MAX_EXCLUSIONS,
    )

    @property
    def evidence_refs(self) -> tuple[str, ...]:
        return tuple(entry.evidence_ref for entry in self.entries)

    def as_prompt_payload(self) -> dict[str, Any]:
        return {
            "purpose": self.purpose,
            "entries": [entry.model_dump(mode="json") for entry in self.entries],
            "evidence_refs": list(self.evidence_refs),
        }


@runtime_checkable
class MemoryContextRetriever(Protocol):
    """Preserve truthful origins; select eligible entries before query limits.
    Consumers recheck sources and preserve the selected order. They cannot
    recover candidates that an extension omitted before returning its result.
    """

    async def retrieve(self, request: MemoryContextRequest) -> MemoryContext: ...


class StoreMemoryContextRetriever:
    """MemoryStore-backed retriever using explicit scans only."""

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    async def retrieve(self, request: MemoryContextRequest) -> MemoryContext:
        policy = request.policy
        if not policy.enabled or not policy.queries:
            return MemoryContext(purpose=request.purpose)

        entries: list[MemoryContextEntry] = []
        exclusions: list[MemoryContextExclusion] = []
        for query in policy.queries:
            scanned = await self._store.scan(
                query.scope,
                query.scope_id,
                key_prefix=query.key_prefix,
            )
            eligible: list[MemoryContextEntry] = []
            for entry in scanned:
                candidate = _context_entry(entry)
                # A current caller declaration applies only to records read here.
                # It cannot authorize unknown results supplied by another retriever.
                if (
                    candidate.origin is None
                    and not _legacy_observation_message(candidate)
                    and query.unattributed == "business"
                ):
                    candidate = candidate.model_copy(update={
                        "origin": MemoryOrigin(kind=MemoryOriginKind.BUSINESS),
                    })
                reason = _exclusion(candidate)
                if reason is None:
                    eligible.append(candidate)
                elif len(exclusions) < _MAX_EXCLUSIONS:
                    exclusions.append(reason)
            for candidate in eligible[-query.limit :]:
                entries.append(candidate)
                if len(entries) >= policy.max_entries:
                    return MemoryContext(
                        purpose=request.purpose,
                        entries=tuple(entries),
                        exclusions=tuple(exclusions),
                    )
        return MemoryContext(
            purpose=request.purpose, entries=tuple(entries), exclusions=tuple(exclusions),
        )


def admit_memory_context(
    context: MemoryContext, request: MemoryContextRequest,
) -> MemoryContext:
    """Apply the same source boundary before any framework prompt consumes memory."""

    policy = request.policy
    if not policy.enabled or not policy.queries:
        return MemoryContext(purpose=request.purpose)
    exclusions = list(context.exclusions)
    eligible: list[MemoryContextEntry] = []
    for entry in context.entries:
        reason = _exclusion(entry)
        if reason is None and not any(_matches(entry, query) for query in policy.queries):
            reason = MemoryContextExclusion(
                evidence_ref=entry.evidence_ref, reason_code="outside_query",
            )
        if reason is not None:
            if len(exclusions) < _MAX_EXCLUSIONS:
                exclusions.append(reason)
            continue
        eligible.append(entry)
    return MemoryContext(
        purpose=request.purpose,
        entries=tuple(eligible[:policy.max_entries]),
        exclusions=tuple(exclusions),
    )


def _matches(entry: MemoryContextEntry, query: MemoryContextQuery) -> bool:
    return (
        entry.scope is query.scope
        and entry.scope_id == query.scope_id
        and (query.key_prefix is None or entry.key.startswith(query.key_prefix))
    )


def _legacy_observation_message(entry: MemoryContextEntry) -> bool:
    # Historical producer markers can exclude a record, never authorize it.
    return (
        entry.metadata.get("source") == "observability_agent_turn_projection"
        or str(entry.metadata.get("memory_idempotency_key", "")).startswith("agent-turn:")
    )


def _exclusion(entry: MemoryContextEntry) -> MemoryContextExclusion | None:
    if _legacy_observation_message(entry) or (
        entry.origin is not None
        and entry.origin.kind is MemoryOriginKind.OBSERVATION_MESSAGE
    ):
        reason: Literal[
            "observation_message", "communication_requires_control", "origin_unbound",
        ] = "observation_message"
    elif entry.origin is None:
        reason = "origin_unbound"
    elif entry.origin.kind is MemoryOriginKind.COMMUNICATION:
        reason = "communication_requires_control"
    else:
        return None
    return MemoryContextExclusion(evidence_ref=entry.evidence_ref, reason_code=reason)


def _context_entry(entry: MemoryEntry) -> MemoryContextEntry:
    return MemoryContextEntry(
        scope=entry.scope,
        scope_id=entry.scope_id,
        key=entry.key,
        value=entry.value,
        evidence_ref=_memory_evidence_ref(entry),
        metadata=dict(entry.metadata),
        created_at=entry.created_at.isoformat(),
        origin=entry.origin,
    )


def _memory_evidence_ref(entry: MemoryEntry) -> str:
    return f"memory://{entry.scope.value}/{entry.scope_id}/{entry.key}"
