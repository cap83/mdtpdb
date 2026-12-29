# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Transport-neutral handler for primary catalog replication requests."""

from __future__ import annotations

import hmac
import threading
import time

PROTOCOL_VERSION = 1
REPLICATION_ACTION = "mdtpdb_replication"


class ReplicationAheadError(RuntimeError):
    """The replica asks for a version the primary does not have."""


class ReplicationService:
    """Validate and serve authenticated primary replication actions.

    The service is transport-neutral: the Flight action handler calls
    :meth:`request`, and the same service can be used by tests without
    starting a network listener.
    """

    def __init__(
        self,
        *,
        token: str,
        identity,
        current_version,
        change_log_after,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.token = str(token)
        self.identity = identity
        self.current_version = current_version
        self.change_log_after = change_log_after
        self._stop_event = stop_event or threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def request(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("replication request must be an object")
        provided = str(payload.get("token") or "")
        if not self.token or not hmac.compare_digest(self.token, provided):
            raise PermissionError("replication unauthorized")
        operation = str(payload.get("op") or "")
        if operation == "identity":
            return {
                "protocol": PROTOCOL_VERSION,
                **dict(self.identity() or {}),
            }
        if operation != "changes":
            raise ValueError(f"unsupported replication operation: {operation!r}")
        try:
            after = int(payload.get("after", 0))
            limit = int(payload.get("limit", 256))
            wait_ms = int(payload.get("wait_ms", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError("replication integer parameter is invalid") from exc
        if after < 0 or limit < 1 or wait_ms < 0:
            raise ValueError("replication parameter out of range")
        return self.changes(
            after=after,
            limit=min(limit, 1000),
            wait_ms=min(wait_ms, 60000),
        )

    def changes(self, *, after: int, limit: int, wait_ms: int) -> dict:
        deadline = time.monotonic() + max(0, wait_ms) / 1000.0
        while True:
            current = int(self.current_version())
            if after > current:
                raise ReplicationAheadError(
                    f"replica version {after} is ahead of primary version "
                    f"{current}"
                )
            if (
                after < current
                or wait_ms <= 0
                or self._stop_event.is_set()
            ):
                changes = [
                    {"version": version, "payload": payload}
                    for version, payload in self.change_log_after(after)[:limit]
                ]
                return {
                    "protocol": PROTOCOL_VERSION,
                    **dict(self.identity() or {}),
                    "after": after,
                    "changes": changes,
                    "current_version": current,
                }
            if time.monotonic() >= deadline:
                return {
                    "protocol": PROTOCOL_VERSION,
                    **dict(self.identity() or {}),
                    "after": after,
                    "changes": [],
                    "current_version": current,
                }
            self._stop_event.wait(0.05)
