# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL connection lifecycle and query dispatch."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Callable, Optional

from mdtpdb.catalog.api.lock import metadata_actor
from mdtpdb.runtime.client_address import normalize_client_ip
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.query_profile import query_hash, statement_class
from mdtpdb.protocols.postgres.text import redact_sql


class ConnectionLifecycleMixin:
    """Connection mixin for connect, auth, query dispatch and disconnect."""

    def handle_connect(
        self,
        ip: str,
        port: int,
        server_name: str = None,
        metadata=None,
        callback: Callable[..., None] = lambda *a, **k: None,
    ) -> None:
        lookup = getattr(self.server, "pg_client_peer", None)
        peer = None
        if lookup is not None:
            try:
                peer = lookup(port)
            except Exception:
                log.exception("pg: client peer lookup failed")
        if peer is not None:
            self.client_addr = f"{peer[0]}:{peer[1]}"
        else:
            self.client_addr = f"{ip}:{port}"
        self.client_metadata = metadata or {}
        register = getattr(self.server, "register_pg_connection", None)
        if register is not None:
            register(ip, port, self)
        return callback(True)

    def handle_auth(
        self,
        user: str,
        password: str,
        host: str,
        database: Optional[str] = None,
        callback: Callable[..., None] = lambda *a, **k: None,
    ) -> None:
        ok = False
        try:
            ok = bool(self.server.authenticate(user or "", password or ""))
        except Exception:
            log.exception("pg: authentication error for user %r", user)

        if ok:
            self.user = user
            self.password = password
            self.database = database
            log.info("pg: auth ok user=%s database=%s", user, database)
        else:
            log.warning("pg: auth failed user=%s database=%s", user, database)
            metrics = getattr(self.server, "metrics", None)
            if metrics is not None:
                metrics.auth_failure("invalid")

        callback(ok)

    def handle_query(
        self,
        sql: str,
        callback: Callable[..., None] = lambda *a, **k: None,
        **kwargs,
    ) -> None:
        # riffq calls the handler on a single thread; a long query would otherwise
        # block the other connections (including session monitoring).
        self.executor.submit(self._run_query, sql, callback, **kwargs)

    def _run_query(
        self,
        sql: str,
        callback: Callable[..., None],
        **kwargs,
    ) -> None:
        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()
        started_at = time.time()
        client_ip = normalize_client_ip(self.client_addr)
        self._query_session_used = False
        status = "ok"
        code: str | None = None
        error: str | None = None

        if metrics is not None:
            metrics.query_started("pg")

        def observed(*args, **kwargs):
            nonlocal status, code, error
            payload = args[0] if args else None
            if kwargs.get("is_error") or (
                isinstance(payload, tuple) and payload and payload[0] == "ERROR"
            ):
                status = "error"
                if isinstance(payload, tuple) and len(payload) > 1:
                    code = str(payload[1])
                if isinstance(payload, tuple) and len(payload) > 2:
                    error = str(payload[2])
            return callback(*args, **kwargs)

        try:
            with metadata_actor(
                session_id=self._session_id,
                user=self.user,
                query=redact_sql(sql),
            ):
                self._handle_query(sql, observed, **kwargs)
        except Exception as exc:
            status = "error"
            code = code or "XX000"
            error = str(exc)
            log.exception("pg: unhandled query error")
            try:
                observed(("ERROR", "XX000", "internal error"), is_error=True)
            except Exception:
                log.exception("pg: failed to report error")
        finally:
            elapsed = time.perf_counter() - started
            if metrics is not None:
                metrics.query_finished(
                    "pg",
                    status,
                    elapsed,
                    code,
                )
            query_log = getattr(self.server, "query_log", None)
            if query_log is not None:
                query_log.record(
                    sql=sql,
                    user=self.user,
                    database=self.database,
                    schema=None,
                    session_id=self._session_id,
                    client_ip=client_ip,
                    status=status,
                    code=code,
                    error=error,
                    started_at=started_at,
                    duration_seconds=elapsed,
                )
            profile_log = getattr(self.server, "profile_log", None)
            if (
                profile_log is not None
                and getattr(profile_log, "enabled", False)
                and not getattr(self, "_query_session_used", False)
            ):
                profile_status = (
                    "canceled" if code == "57014" else status
                )
                profile_log.record(
                    {
                        "record_type": "query",
                        "profile_id": "qp_" + uuid.uuid4().hex[:16],
                        "started_at": datetime.fromtimestamp(
                            started_at, timezone.utc
                        )
                        .isoformat(timespec="milliseconds")
                        .replace("+00:00", "Z"),
                        "protocol": "pg",
                        "user_name": self.user or "",
                        "database_name": self.database or "",
                        "schema_name": "",
                        "client_ip": client_ip or "",
                        "session_id": str(self._session_id or ""),
                        "kind": "pg_local",
                        "statement_class": statement_class(sql),
                        "query_hash": query_hash(sql),
                        "status": profile_status,
                        "sqlstate": str(code or ""),
                        "error": str(error or ""),
                        "sql": sql,
                        "duration_ms": round(elapsed * 1000.0, 3),
                        "operation_id": "",
                        "target": "",
                        "rows_returned": 0,
                        "rows_affected": 0,
                        "bytes_returned": 0,
                        "bytes_written": 0,
                        "client_wait_ms": 0.0,
                        "plan_ms": None,
                        "execution_ms": None,
                        "cpu_ms": None,
                        "peak_memory_bytes": None,
                        "spill_bytes": None,
                        "read_bytes": None,
                        "write_bytes": None,
                        "rows_scanned": 0,
                        "selected_partitions": [],
                        "selected_files": [],
                        "plan_nodes": [],
                        "stages": [
                            {
                                "stage": "gateway",
                                "sequence": 0,
                                "duration_ms": round(elapsed * 1000.0, 3),
                            }
                        ],
                    }
                )

    def handle_disconnect(
        self,
        ip: str,
        port: int,
        callback: Callable[..., None] = lambda *a, **k: None,
    ) -> None:
        if self._client is not None:
            try:
                self._client.logout()
            except Exception:
                log.exception("pg: failed to close flight session")

        if self._session_id is not None:
            log.info("pg: disconnect session=%s user=%s", self._session_id, self.user)
        unregister = getattr(self.server, "unregister_pg_connection", None)
        if unregister is not None:
            unregister(ip, port)

        self._client = None
        self._session_id = None
        return callback(True)
