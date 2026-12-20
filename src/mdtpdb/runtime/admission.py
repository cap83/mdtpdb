# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-wide admission queue for heavy operations."""

from __future__ import annotations

import threading


class AdmissionLimit:
    """Bound concurrent query, DML, ingestion and merge operations.

    Zero (the default) disables admission.  Waiting is FIFO by ticket so a
    continuous stream of new operations cannot starve an already queued one.
    """

    def __init__(self, limit: int = 0) -> None:
        self.limit = max(0, int(limit or 0))
        self._condition = threading.Condition()
        self._active = 0
        self._next_ticket = 0
        self._queue = []
        self._closed = False

    @property
    def enabled(self) -> bool:
        return self.limit > 0

    def acquire(self) -> None:
        with self._condition:
            if self._closed:
                raise RuntimeError("admission queue is closed")
            if self.limit <= 0:
                return
            ticket = self._next_ticket
            self._next_ticket += 1
            self._queue.append(ticket)
            try:
                while not self._closed and (
                    self._active >= self.limit or self._queue[0] != ticket
                ):
                    self._condition.wait()
                if self._closed:
                    raise RuntimeError("admission queue is closed")
                self._queue.pop(0)
                self._active += 1
            except Exception:
                try:
                    self._queue.remove(ticket)
                except ValueError:
                    pass
                self._condition.notify_all()
                raise

    def release(self) -> None:
        with self._condition:
            if self.limit <= 0:
                return
            if self._active > 0:
                self._active -= 1
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def snapshot(self) -> dict:
        with self._condition:
            return {
                "limit": self.limit,
                "active": self._active,
                "waiting": len(self._queue),
                "closed": self._closed,
            }
