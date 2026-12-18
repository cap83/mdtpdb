"""Coordinator-owned logical session registry."""

from __future__ import annotations

import hmac
import threading


class SessionNotFound(LookupError):
    """No active session exists for the requested id."""


class SessionTokenError(PermissionError):
    """The session token does not match the active session."""


class SessionManager:
    """Track session workers and their per-session secrets.

    The manager belongs to the coordinator even when protocol handling runs in
    a gateway process; gateways resolve and validate sessions through it.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.workers = {}
        self.session_tokens = {}

    def register(self, worker, token: str) -> None:
        session_id = worker.session.session_id
        with self.lock:
            self.workers[session_id] = worker
            self.session_tokens[session_id] = token

    def remove(self, session_id: str):
        with self.lock:
            worker = self.workers.pop(session_id, None)
            self.session_tokens.pop(session_id, None)
        return worker

    def get(self, session_id: str | None):
        if not session_id:
            return None
        with self.lock:
            return self.workers.get(session_id)

    def validate(self, session_id: str | None, token: str | None):
        with self.lock:
            worker = self.workers.get(session_id) if session_id else None
            expected = self.session_tokens.get(session_id) if session_id else None
        if worker is None:
            raise SessionNotFound("session not found")
        if not expected or not token or not hmac.compare_digest(str(token), expected):
            raise SessionTokenError("invalid session token")
        return worker

    def snapshot(self) -> list:
        with self.lock:
            return list(self.workers.values())

    def count(self) -> int:
        with self.lock:
            return len(self.workers)

    def active_workers(self) -> int:
        return sum(
            1
            for worker in self.snapshot()
            if getattr(worker, "state", None) == "running"
        )
