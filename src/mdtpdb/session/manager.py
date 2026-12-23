# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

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
        self.pending = {}

    def register(self, worker, token: str) -> None:
        session_id = worker.session.session_id
        with self.lock:
            self.workers[session_id] = worker
            self.session_tokens[session_id] = token

    def remove(self, session_id: str):
        generators = []
        with self.lock:
            worker = self.workers.pop(session_id, None)
            self.session_tokens.pop(session_id, None)
            for ticket in [
                key
                for key, entry in self.pending.items()
                if entry[0] == session_id
            ]:
                entry = self.pending.pop(ticket, None)
                if entry is not None:
                    generators.append(entry[1])
        for generator in generators:
            close = getattr(generator, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        return worker

    def add_pending(self, ticket: str, session_id: str, generator) -> None:
        with self.lock:
            self.pending[ticket] = (session_id, generator)

    def get_pending(self, session_id: str, ticket: str):
        with self.lock:
            entry = self.pending.get(ticket)
        if entry is None or entry[0] != session_id:
            return None
        return entry[1]

    def drop_pending(self, ticket: str) -> None:
        with self.lock:
            self.pending.pop(ticket, None)

    def take_pending(self, session_id: str) -> list:
        """Remove and return all pending result states for one session."""
        with self.lock:
            tickets = [
                ticket
                for ticket, entry in self.pending.items()
                if entry[0] == session_id
            ]
            states = []
            for ticket in tickets:
                entry = self.pending.pop(ticket, None)
                if entry is not None:
                    states.append(entry[1])
            return states

    def pending_states(self) -> list:
        with self.lock:
            return [entry[1] for entry in self.pending.values()]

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

    def count_for_user(self, user: str | None) -> int:
        needle = (user or "").lower()
        with self.lock:
            return sum(
                1
                for worker in self.workers.values()
                if (getattr(worker.session, "user", None) or "").lower() == needle
            )

    def active_workers(self) -> int:
        return sum(
            1
            for worker in self.snapshot()
            if getattr(worker, "state", None) == "running"
        )
