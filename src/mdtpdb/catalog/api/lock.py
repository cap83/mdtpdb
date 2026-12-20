# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog write lock with owner/waiting metadata for system views."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar


_actor: ContextVar[dict | None] = ContextVar(
    "mdp_metadata_actor",
    default=None,
)


def current_actor() -> dict:
    return dict(_actor.get() or {})


@contextmanager
def metadata_actor(
    *,
    session_id: str | None,
    user: str | None,
    query: str | None,
):
    """Attach the current SQL/connection identity to catalog lock waits."""
    token = _actor.set(
        {
            "session_id": session_id,
            "user": user,
            "query": query,
        }
    )
    try:
        yield
    finally:
        _actor.reset(token)


class CatalogLock:
    """Reentrant lock that records its owner and waiting threads.

    The lock is still a `threading.RLock`; the extra state is only for
    diagnostics (``mdp.sessions.locked_by`` / ``blocked_by``).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = threading.Lock()
        self._owner: dict | None = None
        self._waiters: dict[int, dict] = {}
        self._depth = 0

    def acquire(self) -> bool:
        thread_id = threading.get_ident()
        actor = current_actor()

        with self._state:
            if self._owner is not None and self._owner["thread_id"] == thread_id:
                self._depth += 1
                return True
            self._waiters[thread_id] = {
                "thread_id": thread_id,
                "since": time.monotonic(),
                **actor,
            }

        self._lock.acquire()

        with self._state:
            self._waiters.pop(thread_id, None)
            self._owner = {
                "thread_id": thread_id,
                "since": time.monotonic(),
                **actor,
            }
            self._depth = 1
        return True

    def release(self) -> None:
        with self._state:
            if self._depth > 1:
                self._depth -= 1
                return
            self._depth = 0
            self._owner = None
        self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False

    def snapshot(self) -> dict:
        with self._state:
            owner = dict(self._owner) if self._owner is not None else None
            waiters = [dict(item) for item in self._waiters.values()]
        return {"owner": owner, "waiters": waiters}
