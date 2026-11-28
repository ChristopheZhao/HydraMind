"""Control-local persistence adapter for RuntimeSession storage."""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable
from typing import Any

from hydramind.control.models import RuntimeSession
from hydramind.control.store import SessionStore

MissingSessionFactory = Callable[[str], Exception]


class _ReentrantSessionLock:
    """Per-session async lock that serializes distinct tasks while allowing same-task re-entry."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task[Any] | None = None
        self._depth = 0

    async def __aenter__(self) -> _ReentrantSessionLock:
        current = asyncio.current_task()
        if current is not None and self._owner is current:
            self._depth += 1
            return self
        await self._lock.acquire()
        self._owner = current
        self._depth = 1
        return self

    async def __aexit__(self, *_: object) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._owner = None
            self._lock.release()


class SessionRepository:
    """Small adapter around SessionStore read/write operations."""

    def __init__(self, store: SessionStore) -> None:
        self._store = store
        self._locks: weakref.WeakValueDictionary[str, _ReentrantSessionLock] = (
            weakref.WeakValueDictionary()
        )

    def session_lock(self, session_id: str) -> _ReentrantSessionLock:
        """Return an in-process per-session write lock for concurrent fan-out."""

        lock = self._locks.get(session_id)
        if lock is None:
            lock = _ReentrantSessionLock()
            self._locks[session_id] = lock
        return lock

    async def get_required(
        self,
        session_id: str,
        *,
        missing: MissingSessionFactory,
    ) -> RuntimeSession:
        session = await self._store.get(session_id)
        if session is None:
            raise missing(session_id)
        return session

    async def put(self, session: RuntimeSession) -> None:
        await self._store.put(session)


__all__ = ["SessionRepository"]
