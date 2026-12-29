# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Pull client for the primary catalog replication endpoint."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .http_server import PROTOCOL_VERSION


class ReplicationClientError(RuntimeError):
    """The primary replication endpoint failed."""


class ReplicationClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.token = str(token)
        self.timeout_seconds = float(timeout_seconds)

    def _get(self, path: str, params: dict | None = None, *, timeout=None) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=(
                    self.timeout_seconds
                    if timeout is None
                    else float(timeout)
                ),
            ) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            raise ReplicationClientError(
                f"replication endpoint HTTP {exc.code}: {detail[:500]}"
            ) from exc
        except Exception as exc:
            raise ReplicationClientError(
                f"replication endpoint request failed: {exc}"
            ) from exc
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ReplicationClientError(
                "replication endpoint returned invalid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise ReplicationClientError(
                "replication endpoint returned a non-object JSON payload"
            )
        protocol = payload.get("protocol")
        if protocol != PROTOCOL_VERSION:
            raise ReplicationClientError(
                f"unsupported replication protocol {protocol!r}"
            )
        return payload

    def identity(self) -> dict:
        return self._get("/replication/v1/identity")

    def changes(
        self,
        *,
        after: int,
        limit: int,
        wait_ms: int,
    ) -> dict:
        return self._get(
            "/replication/v1/changes",
            {
                "after": int(after),
                "limit": int(limit),
                "wait_ms": int(wait_ms),
            },
            timeout=max(
                self.timeout_seconds,
                int(wait_ms) / 1000.0 + 10.0,
            ),
        )
