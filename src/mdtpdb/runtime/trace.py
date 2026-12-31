# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Optional low-overhead timing traces for SELECT paths.

Traces are disabled unless ``MDTPDB_TRACE`` is truthy.  When enabled, one JSON
object prefixed with ``mdp_trace `` is written through the normal server
logger:

.. code-block:: text

    mdp_trace {"id": "...", "kind": "select", "protocol": "pg", ...}

Stage names are intentionally stable so the external benchmark workspace can
aggregate them without depending on implementation details:

* ``metadata`` — catalog metadata request.
* ``setup`` — session temp-table discovery and enum type registration;
  sub-stages ``setup_enum`` and ``setup_temp_tables``.
* ``parse`` — sqlglot parse and statement validation.
* ``rewrite`` — catalog substitution and permission/surface rewrites.
* ``execute`` — query execute/plan call and result schema preparation.
* ``result_return`` — result production, serialization and slot handoff.

Only server-side work at the instrumented boundaries is timed.  A trace is
diagnostic data, not a correctness or billing contract.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from mdtpdb.runtime.logger import log
from mdtpdb.runtime.query_profile import query_hash, statement_class

_TRUTHY = {"1", "true", "yes", "on"}


def trace_enabled() -> bool:
    """Return whether tracing is enabled for this process."""

    return os.environ.get("MDTPDB_TRACE", "").strip().lower() in _TRUTHY


class Trace:
    """Mutable per-request timing collector."""

    def __init__(
        self,
        kind: str,
        protocol: str | None = None,
        sql: str | None = None,
        profile_queue=None,
        profile_emit=None,
        profile_context: dict | None = None,
        profile_sql: str | None = None,
        **fields: Any,
    ) -> None:
        self.kind = kind
        self.protocol = protocol
        self.id = "tr_" + uuid.uuid4().hex[:12]
        self.profile_id = "qp_" + uuid.uuid4().hex[:16]
        self.started = time.perf_counter()
        self.started_at = time.time()
        self.stages: dict[str, float] = {}
        self._profile_queue = profile_queue
        self._profile_emit = profile_emit
        self._profile_context = dict(profile_context or {})
        self._profile_sql = sql if profile_sql is None else profile_sql
        self._debug = trace_enabled()
        self._finished = False
        self.fields: dict[str, Any] = {
            key: value for key, value in fields.items() if value is not None
        }
        if sql is not None:
            self.fields["sql"] = sql[:1000]

    def add(self, name: str, seconds: float, **fields: Any) -> None:
        """Add a measured stage (multiple calls accumulate)."""

        self.stages[name] = self.stages.get(name, 0.0) + max(0.0, seconds)
        if fields:
            stage_fields = self.fields.setdefault("stage_fields", {})
            stage_fields.setdefault(name, []).append(
                {
                    key: value
                    for key, value in fields.items()
                    if value is not None
                }
            )

    def update(self, **fields: Any) -> None:
        """Attach result data to the final trace object."""

        self.fields.update(fields)

    @contextmanager
    def stage(self, name: str, **fields: Any):
        """Time a block; records the stage even when it raises."""

        started = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, time.perf_counter() - started, **fields)

    def finish(
        self,
        *,
        status: str = "ok",
        code: str | None = None,
        error: str | None = None,
        **fields: Any,
    ) -> None:
        """Emit one JSON trace line and/or one query profile."""

        if self._finished:
            return
        self._finished = True
        self.update(**fields)
        total_seconds = time.perf_counter() - self.started
        if self._profile_queue is not None or self._profile_emit is not None:
            self._emit_profile(status, code, error, total_seconds)
        if not self._debug:
            return
        payload = {
            "id": self.id,
            "kind": self.kind,
            "protocol": self.protocol,
            "total_seconds": total_seconds,
            "stages": {name: round(value, 6) for name, value in self.stages.items()},
            **{
                key: value
                for key, value in self.fields.items()
                if value is not None
                and key not in {"plan_nodes", "selected_files"}
            },
        }
        log.info(
            "mdp_trace %s",
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            ),
        )

    def _emit_profile(
        self,
        status: str,
        code: str | None,
        error: str | None,
        total_seconds: float,
    ) -> None:
        context = self._profile_context
        sql = self._profile_sql if self._profile_sql is not None else ""
        summary = {
            "record_type": "query",
            "profile_id": self.profile_id,
            "started_at": datetime.fromtimestamp(
                self.started_at, timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "protocol": self.protocol or context.get("protocol", ""),
            "user_name": context.get("user_name") or self.fields.get("user") or "",
            "database_name": (
                context.get("database_name")
                or self.fields.get("database")
                or ""
            ),
            "schema_name": (
                context.get("schema_name")
                or self.fields.get("schema")
                or ""
            ),
            "client_ip": context.get("client_ip", ""),
            "session_id": context.get("session_id", ""),
            "kind": self.kind,
            "status": status,
            "sqlstate": str(code or ""),
            "error": str(error or ""),
            "sql": sql,
            "statement_class": (
                context.get("statement_class") or statement_class(sql)
            ),
            "query_hash": query_hash(sql),
            "duration_ms": round(total_seconds * 1000.0, 3),
            "operation_id": context.get("operation_id", ""),
            "target": context.get("target", ""),
            "rows_returned": int(self.fields.get("rows") or 0),
            "rows_affected": int(self.fields.get("rows_affected") or 0),
            "bytes_returned": int(self.fields.get("bytes") or 0),
            "bytes_written": int(self.fields.get("bytes_written") or 0),
            "client_wait_ms": round(
                float(self.fields.get("client_wait_seconds") or 0.0) * 1000.0,
                3,
            ),
            "plan_ms": self.fields.get("plan_ms"),
            "execution_ms": self.fields.get("execution_ms"),
            "cpu_ms": self.fields.get("cpu_ms"),
            "peak_memory_bytes": self.fields.get("peak_memory_bytes"),
            "spill_bytes": self.fields.get("spill_bytes"),
            "read_bytes": self.fields.get("read_bytes"),
            "write_bytes": self.fields.get("write_bytes"),
            "rows_scanned": self.fields.get("rows_scanned"),
            "selected_partitions": list(
                self.fields.get("selected_partitions") or []
            ),
            "selected_files": list(self.fields.get("selected_files") or []),
            "plan_nodes": list(self.fields.get("plan_nodes") or []),
            "stages": [
                {
                    "stage": name,
                    "sequence": sequence,
                    "duration_ms": round(max(0.0, seconds) * 1000.0, 3),
                }
                for sequence, (name, seconds) in enumerate(self.stages.items())
            ],
        }
        self._put_profile(summary)

    def _put_profile(self, record: dict) -> None:
        queue = self._profile_queue
        try:
            if queue is not None:
                queue.put_nowait(record)
            elif self._profile_emit is not None:
                self._profile_emit(record)
        except Exception:
            # Profiling is diagnostic and must never fail a query.
            pass


def start_trace(
    kind: str,
    *,
    protocol: str | None = None,
    sql: str | None = None,
    profile_queue=None,
    profile_emit=None,
    profile_context: dict | None = None,
    profile_sql: str | None = None,
    **fields: Any,
) -> Trace | None:
    """Create a trace for debug logging and/or a query profile."""

    if not trace_enabled() and profile_queue is None and profile_emit is None:
        return None
    return Trace(
        kind,
        protocol=protocol,
        sql=sql,
        profile_queue=profile_queue,
        profile_emit=profile_emit,
        profile_context=profile_context,
        profile_sql=profile_sql,
        **fields,
    )


@contextmanager
def trace_stage(trace: Trace | None, name: str, **fields: Any):
    """Time a stage only when a trace object is active."""

    if trace is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        trace.add(name, time.perf_counter() - started, **fields)
