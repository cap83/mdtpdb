# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""HTTP pull endpoint for committed catalog change sets."""

from __future__ import annotations

import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from mdtpdb.runtime.logger import log

PROTOCOL_VERSION = 1


class ReplicationHttpServer:
    """Serve identity and change-set pages from the primary coordinator.

    The endpoint is intentionally read-only and exposes only catalog metadata.
    It must be protected by the configured bearer token and an internal network
    or TLS-terminating reverse proxy; it does not listen on the public SQL/Flight
    ports.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        token: str,
        identity,
        current_version,
        change_log_after,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.token = str(token)
        self.identity = identity
        self.current_version = current_version
        self.change_log_after = change_log_after
        self._stop_event = stop_event or threading.Event()
        self._httpd = None
        self._thread = None
        self.address = ""

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, status: int, payload: dict) -> None:
                body = json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                expected = f"Bearer {server.token}"
                provided = str(self.headers.get("Authorization") or "")
                return bool(server.token) and hmac.compare_digest(
                    expected,
                    provided,
                )

            def do_GET(self) -> None:
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                parsed = urlparse(self.path)
                if parsed.path == "/replication/v1/identity":
                    try:
                        payload = server.identity()
                        payload = {
                            "protocol": PROTOCOL_VERSION,
                            **dict(payload or {}),
                        }
                    except Exception as exc:
                        log.exception("replication: identity failed")
                        self._send_json(503, {"error": str(exc)})
                        return
                    self._send_json(200, payload)
                    return
                if parsed.path != "/replication/v1/changes":
                    self._send_json(404, {"error": "not found"})
                    return
                query = parse_qs(parsed.query)
                try:
                    after = int((query.get("after") or ["0"])[0])
                    limit = int((query.get("limit") or ["256"])[0])
                    wait_ms = int((query.get("wait_ms") or ["0"])[0])
                except (TypeError, ValueError):
                    self._send_json(400, {"error": "invalid integer query parameter"})
                    return
                if after < 0 or limit < 1 or wait_ms < 0:
                    self._send_json(400, {"error": "invalid query parameter range"})
                    return
                try:
                    payload = server.changes(
                        after=after,
                        limit=min(limit, 1000),
                        wait_ms=min(wait_ms, 60000),
                    )
                except ReplicationAheadError as exc:
                    self._send_json(409, {"error": str(exc)})
                    return
                except Exception as exc:
                    log.exception("replication: changes request failed")
                    self._send_json(503, {"error": str(exc)})
                    return
                self._send_json(200, payload)

            def log_message(self, format: str, *args) -> None:
                return

        self._httpd = ThreadingHTTPServer(
            (self.host, self.port),
            Handler,
        )
        self._httpd.daemon_threads = True
        self.address = f"{self.host}:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="mdtpdb-replication-http",
            daemon=True,
        )
        self._thread.start()

    def changes(self, *, after: int, limit: int, wait_ms: int) -> dict:
        deadline = time.monotonic() + max(0, wait_ms) / 1000.0
        while True:
            current = int(self.current_version())
            if after > current:
                raise ReplicationAheadError(
                    f"replica version {after} is ahead of primary version {current}"
                )
            if after < current or wait_ms <= 0 or self._stop_event.is_set():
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

    def stop(self) -> None:
        self._stop_event.set()
        httpd = self._httpd
        if httpd is not None:
            try:
                httpd.shutdown()
            finally:
                httpd.server_close()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5)
        self._httpd = None
        self._thread = None


class ReplicationAheadError(RuntimeError):
    """The replica asks for a version the primary does not have."""
