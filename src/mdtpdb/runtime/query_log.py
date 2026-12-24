# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Asynchronous structured SQL query log with retention.

Each process (PostgreSQL gateway and coordinator/Flight) has its own writer and
bounded queue. Files are JSON Lines, rotated by UTC day and size, and pruned by
age. The coordinator's ``mdp.query_log`` system view reads the currently
retained files directly through DuckDB's JSON reader.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from mdtpdb.protocols.postgres.text import redact_sql
from mdtpdb.runtime.logger import log

QUERY_LOG_PREFIX = "query-"
QUERY_LOG_SUFFIX = ".jsonl"
_PRUNE_INTERVAL_SECONDS = 60.0
_BATCH_LINES = 256


def query_log_files(directory: str | Path) -> list[Path]:
    """Return non-empty retained query-log files in chronological name order."""
    root = Path(directory)
    try:
        files = [
            path
            for path in root.iterdir()
            if path.is_file()
            and path.name.startswith(QUERY_LOG_PREFIX)
            and path.name.endswith(QUERY_LOG_SUFFIX)
            and path.stat().st_size > 0
        ]
    except OSError:
        return []
    return sorted(files, key=lambda path: (path.name, path.as_posix()))


class QueryLogWriter:
    """Best-effort bounded asynchronous writer for one gateway process."""

    def __init__(self, config, *, protocol: str) -> None:
        self.config = config
        self.protocol = protocol
        self.directory = Path(config.directory)
        self.enabled = bool(config.enabled)
        self._queue: queue.Queue = queue.Queue(
            maxsize=max(1, int(config.queue_size))
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stats_lock = threading.Lock()
        self._recorded = 0
        self._dropped = 0
        self._last_prune = 0.0
        self.host = socket.gethostname()

    # --- public API ------------------------------------------------------
    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        self._thread = threading.Thread(
            target=self._run,
            name=f"mdtpdb-query-log-{self.protocol}",
            daemon=True,
        )
        self._thread.start()

    def record(
        self,
        *,
        sql: str,
        user: str | None,
        database: str | None,
        schema: str | None,
        session_id: str | None,
        status: str,
        client_ip: str | None = None,
        code: str | None = None,
        error: str | None = None,
        started_at: float | None = None,
        duration_seconds: float = 0.0,
    ) -> bool:
        if not self.enabled:
            return False
        if self._thread is None:
            self.start()
        row = self._row(
            sql=sql,
            user=user,
            database=database,
            schema=schema,
            session_id=session_id,
            client_ip=client_ip,
            status=status,
            code=code,
            error=error,
            started_at=started_at,
            duration_seconds=duration_seconds,
        )
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            with self._stats_lock:
                self._dropped += 1
            return False
        with self._stats_lock:
            self._recorded += 1
        return True

    def files(self) -> list[Path]:
        return query_log_files(self.directory)

    def stats(self) -> dict:
        with self._stats_lock:
            return {
                "enabled": self.enabled,
                "directory": str(self.directory),
                "protocol": self.protocol,
                "recorded": self._recorded,
                "dropped": self._dropped,
            }

    def close(self) -> None:
        self._stop.set()
        if self._thread is None:
            return
        try:
            self._queue.put(None, timeout=2.0)
        except queue.Full:
            pass
        self._thread.join(timeout=5.0)
        self._thread = None

    # --- internals -------------------------------------------------------
    def _row(
        self,
        *,
        sql: str,
        user: str | None,
        database: str | None,
        schema: str | None,
        session_id: str | None,
        client_ip: str | None,
        status: str,
        code: str | None,
        error: str | None,
        started_at: float | None,
        duration_seconds: float,
    ) -> dict:
        code_text = str(code or "")
        status_text = str(status or "ok")
        if code_text == "57014":
            status_text = "canceled"
        stamp = float(started_at if started_at is not None else time.time())
        started = (
            datetime.fromtimestamp(stamp, timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        sql_text = redact_sql(str(sql or ""))
        max_chars = max(1, int(self.config.max_query_chars))
        if len(sql_text) > max_chars:
            sql_text = sql_text[:max_chars]
        error_text = str(error or "")
        if error_text:
            error_text = (
                error_text.split(" Detail:", 1)[0]
                .splitlines()[0][:500]
            )
        return {
            "started_at": started,
            "host": self.host,
            "protocol": self.protocol,
            "user_name": str(user or ""),
            "database_name": str(database or ""),
            "schema_name": str(schema or ""),
            "client_ip": str(client_ip or ""),
            "session_id": str(session_id or ""),
            "status": status_text,
            "sqlstate": code_text,
            "duration_ms": round(max(0.0, duration_seconds) * 1000.0, 3),
            "error": error_text,
            "sql": sql_text,
        }

    def _prune(self) -> None:
        retention_days = int(self.config.retention_days or 0)
        if retention_days <= 0:
            return
        cutoff = time.time() - retention_days * 86400.0
        try:
            entries = list(self.directory.iterdir())
        except OSError:
            return
        for path in entries:
            if not path.is_file():
                continue
            if not (
                path.name.startswith(QUERY_LOG_PREFIX)
                and path.name.endswith(QUERY_LOG_SUFFIX)
            ):
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass

    def _run(self) -> None:
        handle = None
        file_date: str | None = None
        file_seq = 0
        file_size = 0
        lines: list[dict] = []
        max_bytes = max(1, int(self.config.max_file_mb)) * 1024 * 1024
        flush_interval = max(0.05, float(self.config.flush_interval_seconds))

        def close_handle() -> None:
            nonlocal handle, file_date, file_size
            if handle is not None:
                try:
                    handle.flush()
                    os.fsync(handle.fileno())
                except OSError:
                    pass
                try:
                    handle.close()
                except OSError:
                    pass
            handle = None
            file_date = None
            file_size = 0

        def open_handle() -> None:
            nonlocal handle, file_date, file_seq, file_size
            today = datetime.now(timezone.utc).strftime("%Y%m%d")
            while True:
                name = (
                    f"{QUERY_LOG_PREFIX}{today}-{self.protocol}-"
                    f"{os.getpid()}-{file_seq:04d}{QUERY_LOG_SUFFIX}"
                )
                path = self.directory / name
                file_seq += 1
                if not path.exists():
                    break
            self.directory.mkdir(parents=True, exist_ok=True)
            handle = path.open("a", encoding="utf-8", newline="\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            file_date = today
            file_size = 0

        def flush_lines() -> None:
            nonlocal file_size, file_date
            if not lines:
                return
            try:
                payload = (
                    "\n".join(
                        json.dumps(
                            row,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        for row in lines
                    )
                    + "\n"
                )
                encoded = payload.encode("utf-8")
                today = datetime.now(timezone.utc).strftime("%Y%m%d")
                if (
                    handle is None
                    or file_date != today
                    or file_size + len(encoded) > max_bytes
                ):
                    close_handle()
                    open_handle()
                handle.write(payload)
                handle.flush()
                file_size += len(encoded)
                lines.clear()
            except OSError as exc:
                # A failed log write must never break SQL serving.
                log.warning("query-log: write failed: %s", exc)
                lines.clear()
                close_handle()

        self._prune()
        self._last_prune = time.monotonic()
        try:
            while True:
                try:
                    item = self._queue.get(timeout=flush_interval)
                except queue.Empty:
                    flush_lines()
                    if self._stop.is_set():
                        break
                    now = time.monotonic()
                    if now - self._last_prune >= _PRUNE_INTERVAL_SECONDS:
                        self._prune()
                        self._last_prune = now
                    continue
                if item is None:
                    break
                lines.append(item)
                if len(lines) >= _BATCH_LINES:
                    flush_lines()
            flush_lines()
        finally:
            flush_lines()
            close_handle()
