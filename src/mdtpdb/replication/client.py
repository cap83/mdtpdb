# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Pull client for the primary catalog replication Flight action."""

from __future__ import annotations

import json
import threading

import pyarrow.flight as flight

from .protocol import PROTOCOL_VERSION, REPLICATION_ACTION


class ReplicationClientError(RuntimeError):
    """The primary replication endpoint failed."""


class ReplicationClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 10.0,
        tls_root_certs: bytes | None = None,
    ) -> None:
        self.uri = str(base_url).rstrip("/")
        self.token = str(token)
        self.timeout_seconds = float(timeout_seconds)
        self._tls_root_certs = tls_root_certs
        self._client = None
        self._lock = threading.RLock()

    def _ensure_client(self):
        if self._client is None:
            kwargs = {}
            if self._tls_root_certs is not None:
                kwargs["tls_root_certs"] = self._tls_root_certs
            self._client = flight.FlightClient(self.uri, **kwargs)
        return self._client

    def _close_client_locked(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._close_client_locked()

    def _request(self, payload: dict, *, timeout: float) -> dict:
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        with self._lock:
            try:
                client = self._ensure_client()
                result = next(
                    client.do_action(
                        flight.Action(REPLICATION_ACTION, body),
                        options=flight.FlightCallOptions(timeout=timeout),
                    )
                )
                raw = result.body.to_pybytes()
            except Exception as exc:
                self._close_client_locked()
                raise ReplicationClientError(
                    f"replication Flight action failed: {exc}"
                ) from exc
        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ReplicationClientError(
                "replication endpoint returned invalid JSON"
            ) from exc
        if not isinstance(response, dict):
            raise ReplicationClientError(
                "replication endpoint returned a non-object JSON payload"
            )
        if response.get("protocol") != PROTOCOL_VERSION:
            raise ReplicationClientError(
                "unsupported replication protocol "
                f"{response.get('protocol')!r}"
            )
        return response

    def identity(self) -> dict:
        return self._request(
            {
                "op": "identity",
                "token": self.token,
            },
            timeout=self.timeout_seconds,
        )

    def changes(
        self,
        *,
        after: int,
        limit: int,
        wait_ms: int,
    ) -> dict:
        return self._request(
            {
                "op": "changes",
                "token": self.token,
                "after": int(after),
                "limit": int(limit),
                "wait_ms": int(wait_ms),
            },
            timeout=max(
                self.timeout_seconds,
                int(wait_ms) / 1000.0 + 10.0,
            ),
        )
