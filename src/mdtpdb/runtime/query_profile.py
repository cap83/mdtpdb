# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Bounded JSONL query-profile writer and profile helpers.

Profiles are split from the audit query log on purpose: the audit log remains
a compact statement history, while profiles carry stage timings and row/byte
counters.  Both use the same directory and retention configuration for the
initial MVP; retention and redaction stay in one operator-controlled place.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import random
import re
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from mdtpdb.runtime.logger import log

QUERY_PROFILE_PREFIX = "profile-"
QUERY_PROFILE_SUFFIX = ".jsonl"
_PRUNE_INTERVAL_SECONDS = 60.0
_BATCH_LINES = 128

_FIRST_WORD = re.compile(r"^\s*(?:--[^\n]*\n\s*|/\*.*?\*/\s*)*([A-Za-z_][A-Za-z0-9_]*)", re.S)


def query_profile_files(directory: str | Path) -> list[Path]:
    """Return non-empty retained profile files in chronological name order."""
    root = Path(directory)
    try:
        files = [
            path
            for path in root.iterdir()
            if path.is_file()
            and path.name.startswith(QUERY_PROFILE_PREFIX)
            and path.name.endswith(QUERY_PROFILE_SUFFIX)
            and path.stat().st_size > 0
        ]
    except OSError:
        return []
    return sorted(files, key=lambda path: (path.name, path.as_posix()))


def statement_class(sql: str) -> str:
    """Return a small, stable statement class for profiles."""
    match = _FIRST_WORD.match(str(sql or ""))
    if not match:
        return "UNKNOWN"
    return match.group(1).upper()


def query_hash(sql: str) -> str:
    """Fingerprint SQL by whitespace/case normalization, not bind values."""
    text = " ".join(str(sql or "").split()).lower()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class QueryProfileWriter:
    """Best-effort bounded asynchronous writer for query profile records."""

    def __init__(self, config, *, protocol: str = "profiles", metrics=None) -> None:
        self.config = config
        self.protocol = protocol
        self.metrics = metrics
        self.directory = Path(config.directory)
        self.enabled = bool(getattr(config, "enabled", False))
        self._queue: queue.Queue = queue.Queue(
            maxsize=max(1, int(getattr(config, "queue_size", 10000)))
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stats_lock = threading.Lock()
        self._recorded = 0
        self._dropped = 0
        self._sampled_out = 0
        self._last_prune = 0.0
        self.host = socket.gethostname()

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
            name="mdtpdb-query-profile",
            daemon=True,
        )
        self._thread.start()

    def record(self, record: dict) -> bool:
        if not self.enabled:
            return False
        sample_rate = float(getattr(self.config, "sample_rate", 1.0))
        if sample_rate <= 0.0:
            with self._stats_lock:
                self._sampled_out += 1
            if self.metrics is not None:
                self.metrics.profile_sampled_out()
            return False
        if sample_rate < 1.0 and random.random() >= sample_rate:
            with self._stats_lock:
                self._sampled_out += 1
            if self.metrics is not None:
                self.metrics.profile_sampled_out()
            return False
        if self._thread is None:
            self.start()
        row = self._prepare(record)
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            with self._stats_lock:
                self._dropped += 1
            if self.metrics is not None:
                self.metrics.profile_dropped("queue_full")
            return False
        with self._stats_lock:
            self._recorded += 1
        if self.metrics is not None:
            try:
                self.metrics.profile_recorded(row)
            except Exception:
                pass
        return True

    def stats(self) -> dict:
        with self._stats_lock:
            return {
                "enabled": self.enabled,
                "directory": str(self.directory),
                "recorded": self._recorded,
                "dropped": self._dropped,
                "sampled_out": self._sampled_out,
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

    def _prepare(self, record: dict) -> dict:
        row = dict(record)
        row.setdefault("record_type", "query")
        row.setdefault("host", self.host)
        sql = row.get("sql")
        if sql is not None:
            # Import lazily: runtime.trace imports this module, and the
            # postgres package imports rewrite, so a top-level import would
            # create a cycle.
            from mdtpdb.protocols.postgres.text import redact_sql

            sql = redact_sql(str(sql))
            max_chars = max(
                1, int(getattr(self.config, "max_query_chars", 65536))
            )
            row["sql"] = sql[:max_chars]
        error = row.get("error")
        if error:
            row["error"] = (
                str(error).split(" Detail:", 1)[0].splitlines()[0][:500]
            )
        return row

    def _prune(self) -> None:
        retention_days = int(getattr(self.config, "retention_days", 0) or 0)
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
                path.name.startswith(QUERY_PROFILE_PREFIX)
                and path.name.endswith(QUERY_PROFILE_SUFFIX)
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
        max_bytes = (
            max(1, int(getattr(self.config, "max_file_mb", 64)))
            * 1024
            * 1024
        )
        flush_interval = max(
            0.05,
            float(getattr(self.config, "flush_interval_seconds", 1.0)),
        )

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
                    f"{QUERY_PROFILE_PREFIX}{today}-{self.protocol}-"
                    f"{os.getpid()}-{file_seq:04d}{QUERY_PROFILE_SUFFIX}"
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
                            default=str,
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
                log.warning("query-profile: write failed: %s", exc)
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
