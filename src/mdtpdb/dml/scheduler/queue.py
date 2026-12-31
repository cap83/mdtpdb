# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Asynchronous DML queue.

Permanent-table ``INSERT``/``UPDATE``/``DELETE`` cannot be executed in the
read-only session query path: the parent process owns the catalog and the
parquet manifest.  The PG frontend validates the statement, puts a typed job
on this queue and returns immediately.  Each table gets one ordered worker;
different tables may run in parallel.

Accepted jobs are appended to a binary, fsync-backed WAL before they enter the
in-memory dispatcher.  The WAL is replayed at startup; the dispatcher itself is
bounded and blocks new submitters while it is full.
"""

from __future__ import annotations

import os
import queue
import re
import struct
import threading
import time
import uuid
import zlib
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import sqlglot
from sqlglot import exp

from mdtpdb.catalog.metadata.model import Metadata, TableMetadata
from mdtpdb.runtime.logger import log
from mdtpdb.sql.text import lookup_name, strip_leading_comments
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError
from mdtpdb.sql.string_type_gate import (
    StringTypeGateError,
    validate_unbounded_string_types,
)


@dataclass
class DmlSpec:
    """A validated permanent-table DML statement."""

    kind: str
    sql: str
    database: str
    schema: str
    table: str
    parts: list[str]
    target_columns: list[str] = field(default_factory=list)
    source: exp.Expression | None = None
    expression: exp.Expression | None = None
    table_metadata: TableMetadata | None = None
    #: Validated sort keys for a REORDER job: column, direction, NULLS order.
    order_by: list[dict] = field(default_factory=list)
    wait: bool = False
    wait_timeout: float | None = None


@dataclass
class DmlJob:
    operation_id: str
    spec: DmlSpec
    user: str | None
    status: str = "queued"
    enqueued_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: datetime | None = None
    finished_at: datetime | None = None
    rows_affected: int | None = None
    error: str | None = None
    error_code: str | None = None
    generation: int = 0
    cancel_requested: bool = False
    queue_wait_seconds: float | None = None
    done: threading.Event = field(default_factory=threading.Event, init=False)

    def wait(self, timeout: float | None = None) -> bool:
        return self.done.wait(timeout)

    def row(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "kind": self.spec.kind,
            "database_name": self.spec.database,
            "schema_name": self.spec.schema,
            "table_name": self.spec.table,
            "user_name": self.user,
            "status": self.status,
            "enqueued_at": self.enqueued_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "rows_affected": self.rows_affected,
            "error": self.error,
            "error_code": self.error_code,
        }


def _target_parts(target: exp.Table) -> list[str]:
    return [
        part.name
        for part in (
            target.args.get("catalog"),
            target.args.get("db"),
            target.this,
        )
        if part is not None
    ]


_REORDER_IDENT = r'(?:"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
_ALTER_REORDER = re.compile(
    rf"^\s*alter\s+table\s+"
    rf"(?P<table>{_REORDER_IDENT}(?:\s*\.\s*{_REORDER_IDENT}){{0,2}})\s+"
    r"reorder\s+by\s*\((?P<items>.*)\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _resolve_table_target(
    target: exp.Table,
    metadata: Metadata,
    user: str | None,
    database_hint: str | None,
    privilege: str,
) -> tuple[list[str], TableMetadata] | None:
    parts = _target_parts(target)
    if len(parts) == 1:
        database_name = database_hint or ""
        schema_name = "public"
        table_name = parts[0]
    elif len(parts) == 2:
        database_name = database_hint or ""
        schema_name, table_name = parts
    elif len(parts) == 3:
        database_name, schema_name, table_name = parts
    else:
        raise RewriteError("DML target must be a table", "42601")

    db = lookup_name(metadata.databases, database_name) if database_name else None
    if db is None:
        return None
    schema_obj = lookup_name(db.schemas, schema_name)
    if schema_obj is None:
        return None
    table = lookup_name(schema_obj.tables, table_name)
    if table is None:
        # A temp table is not in the catalog: let the session's native path
        # handle it.  An unknown permanent table will fail there with 42P01.
        return None
    if not table.files and not table.partition_strategy:
        raise RewriteError(
            "permanent DML requires a managed table with a file manifest; "
            "external and S3 tables are read-only",
            "0A000",
        )

    PermissionChecker(metadata, user).check(
        (privilege.upper(),), db, schema_obj, table
    )
    return [db.name, schema_obj.name, table.name], table


def _validate_target(
    expression: exp.Expression,
    metadata: Metadata,
    user: str | None,
    database_hint: str | None,
    kind: str,
) -> tuple[list[str], TableMetadata] | None:
    target = expression.this
    if isinstance(target, exp.Schema):
        target = target.this
    if not isinstance(target, exp.Table):
        raise RewriteError("DML target must be a table", "42601")
    return _resolve_table_target(
        target,
        metadata,
        user,
        database_hint,
        kind,
    )


def _parse_reorder_order(items: str, table: TableMetadata) -> list[dict]:
    try:
        parsed = sqlglot.parse_one(
            f"SELECT 1 ORDER BY {items}",
            read=MdtpDuckDB,
        )
    except Exception as exc:
        raise RewriteError(
            "ALTER TABLE ... REORDER BY has invalid ORDER BY syntax",
            "42601",
        ) from exc
    order = parsed.args.get("order")
    if order is None or not order.expressions:
        raise RewriteError(
            "ALTER TABLE ... REORDER BY requires at least one column",
            "42601",
        )
    result: list[dict] = []
    seen: set[str] = set()
    for ordered in order.expressions:
        if not isinstance(ordered, exp.Ordered):
            raise RewriteError(
                "REORDER BY accepts column names only",
                "42601",
            )
        column = ordered.this
        if (
            not isinstance(column, exp.Column)
            or column.args.get("table")
            or column.args.get("db")
            or column.args.get("catalog")
        ):
            raise RewriteError(
                "REORDER BY accepts unqualified column names only",
                "0A000",
            )
        name = column.name
        matched = next(
            (
                candidate
                for candidate in table.columns
                if candidate.name.lower() == name.lower()
            ),
            None,
        )
        if matched is None:
            raise RewriteError(
                f"column '{name}' does not exist in table '{table.name}'",
                "42703",
            )
        key = matched.name.lower()
        if key in seen:
            raise RewriteError(
                f"duplicate column '{matched.name}' in REORDER BY",
                "42601",
            )
        seen.add(key)
        result.append(
            {
                "column": matched.name,
                "direction": "DESC" if ordered.args.get("desc") else "ASC",
                "nulls": (
                    "NULLS FIRST"
                    if ordered.args.get("nulls_first")
                    else "NULLS LAST"
                ),
            }
        )
    return result


def _parse_reorder(
    text: str,
    metadata: Metadata | None,
    user: str | None,
    database_hint: str | None,
    wait: bool,
    wait_timeout: float | None,
) -> DmlSpec | None:
    match = _ALTER_REORDER.match(text)
    if match is None:
        return None
    if metadata is None:
        return None
    try:
        parsed = sqlglot.parse_one(
            f"SELECT * FROM {match.group('table')}",
            read=MdtpDuckDB,
        )
    except Exception as exc:
        raise RewriteError(
            "ALTER TABLE ... REORDER BY has invalid table name",
            "42601",
        ) from exc
    from_ = parsed.args.get("from_") or parsed.args.get("from")
    table_node = getattr(from_, "this", None)
    if not isinstance(table_node, exp.Table):
        raise RewriteError(
            "ALTER TABLE ... REORDER BY requires a table target",
            "42601",
        )
    target = _resolve_table_target(
        table_node,
        metadata,
        user,
        database_hint,
        "UPDATE",
    )
    if target is None:
        raise RewriteError(
            f"table '{match.group('table').strip()}' does not exist",
            "42P01",
        )
    parts, table = target
    if str(table.location or "").lower().startswith("s3://"):
        raise RewriteError(
            "REORDER BY is not supported for external S3 tables",
            "0A000",
        )
    order_by = _parse_reorder_order(match.group("items"), table)
    return DmlSpec(
        kind="reorder",
        sql=text,
        database=parts[0],
        schema=parts[1],
        table=parts[2],
        parts=parts,
        table_metadata=table,
        order_by=order_by,
        wait=wait,
        wait_timeout=wait_timeout,
    )


def _finalize_dml(
    *,
    expression,
    text: str,
    kind: str,
    wait: bool,
    wait_timeout: float | None,
    metadata: Metadata,
    user: str | None,
    database_hint: str | None,
) -> DmlSpec | None:
    target = _validate_target(
        expression, metadata, user, database_hint, kind
    )
    if target is None:
        # Not a catalog table: a temp table (or an unknown table that the
        # native session will resolve).  Keep DuckDB's full DML surface.
        return None

    if expression.args.get("returning"):
        raise RewriteError("RETURNING is not supported for permanent DML", "0A000")
    if expression.args.get("conflict") or expression.args.get("on_conflict"):
        raise RewriteError(
            "ON CONFLICT is not supported for permanent DML", "0A000"
        )
    parts, table = target

    if kind == "update" and table.partition_strategy:
        # Moving a row to another partition is a separate operation in the
        # partition MVP. Reject key updates explicitly instead of silently
        # writing a row outside its partition bounds.
        partition_key = (table.partition_column or "").lower()
        for assignment in expression.expressions:
            column = assignment.this
            if isinstance(column, exp.Column) and column.name.lower() == partition_key:
                raise RewriteError(
                    "UPDATE of the partition key is not supported for "
                    "partitioned tables",
                    "0A000",
                )

    target_columns: list[str] = []
    source = None
    if kind == "insert":
        target = expression.this
        if isinstance(target, exp.Schema):
            target_columns = [column.name for column in target.expressions]
        source = expression.expression
        while isinstance(source, (exp.Subquery, exp.Paren)):
            source = source.this
        if source is None:
            raise RewriteError("INSERT requires VALUES or SELECT", "42601")

    return DmlSpec(
        kind=kind,
        sql=text,
        database=parts[0],
        schema=parts[1],
        table=parts[2],
        parts=parts,
        target_columns=target_columns,
        source=source,
        expression=expression,
        table_metadata=table,
        wait=wait,
        wait_timeout=wait_timeout,
    )


def parse_dml(
    sql: str,
    metadata: Metadata | None,
    user: str | None,
    database_hint: str | None = None,
    temp_tables=None,
    *,
    metadata_lock=None,
    metadata_getter=None,
) -> DmlSpec | None:
    """Parse and validate a basic permanent-table DML statement.

    Returns None for non-DML SQL.  The supported surface is intentionally
    small: one INSERT/UPDATE/DELETE, no RETURNING and no ON CONFLICT.

    When ``metadata_lock`` and ``metadata_getter`` are supplied, the (possibly
    very large) SQL text is parsed before acquiring the catalog lock; only
    target validation runs under the lock. This keeps bulk multi-row INSERTs
    from starving authentication and other catalog readers.
    """
    text = strip_leading_comments(sql.strip())
    if not text:
        return None

    wait = False
    wait_timeout = None
    wait_match = re.search(
        r"\s+WAIT(?:\s+(?P<seconds>\d+(?:\.\d+)?))?\s*;?\s*$",
        text,
        re.IGNORECASE,
    )
    if wait_match is not None:
        wait = True
        seconds = wait_match.group("seconds")
        wait_timeout = float(seconds) if seconds is not None else None
        text = text[: wait_match.start()].rstrip()

    try:
        validate_unbounded_string_types(text)
    except StringTypeGateError as exc:
        raise RewriteError(str(exc), "0A000") from exc

    if _ALTER_REORDER.match(text) is not None:
        if metadata_lock is not None and metadata_getter is not None:
            with metadata_lock:
                return _parse_reorder(
                    text,
                    metadata_getter(),
                    user,
                    database_hint,
                    wait,
                    wait_timeout,
                )
        return _parse_reorder(
            text,
            metadata,
            user,
            database_hint,
            wait,
            wait_timeout,
        )

    try:
        expression = sqlglot.parse_one(text, read=MdtpDuckDB)
    except Exception:
        return None

    if isinstance(expression, exp.Insert):
        kind = "insert"
    elif isinstance(expression, exp.Update):
        kind = "update"
    elif isinstance(expression, exp.Delete):
        kind = "delete"
    else:
        return None

    if temp_tables:
        target_node = expression.this
        if isinstance(target_node, exp.Schema):
            target_node = target_node.this
        if isinstance(target_node, exp.Table):
            candidate = _target_parts(target_node)
            if len(candidate) == 1 and candidate[0].lower() in {
                str(name).lower() for name in temp_tables
            }:
                # A session TEMP table shadows an unqualified catalog name.
                return None

    if metadata_lock is not None and metadata_getter is not None:
        with metadata_lock:
            return _finalize_dml(
                expression=expression,
                text=text,
                kind=kind,
                wait=wait,
                wait_timeout=wait_timeout,
                metadata=metadata_getter(),
                user=user,
                database_hint=database_hint,
            )
    return _finalize_dml(
        expression=expression,
        text=text,
        kind=kind,
        wait=wait,
        wait_timeout=wait_timeout,
        metadata=metadata,
        user=user,
        database_hint=database_hint,
    )


class DmlWalError(RuntimeError):
    """The WAL is corrupt or cannot be written."""


class DmlWal:
    """Append-only binary WAL for accepted DML jobs.

    Record layout (big endian)::

        magic    8s   b"MDPDML2\0"
        version  B    2
        type     B    1=enqueue, 2=done
        flags    H    0
        length   I    payload length
        crc32    I    CRC32 of payload
        payload  ...  compact field encoding

    The format is intentionally not backward compatible with the old JSONL
    WAL.  A non-v2 file raises DmlWalError instead of being silently ignored.
    """

    MAGIC = b"MDPDML2\0"
    VERSION = 2
    HEADER = struct.Struct(">8sBBHII")
    TYPE_ENQUEUE = 1
    TYPE_DONE = 2
    NULL_U32 = 0xFFFFFFFF
    GROUP_FSYNC_WINDOW_MS = 5.0

    def __init__(
        self,
        path: Path,
        *,
        group_fsync: bool = False,
        group_fsync_window_ms: float | None = None,
        group_fsync_max_records: int = 256,
        group_fsync_max_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._group_fsync = bool(group_fsync)
        self._group_window = max(
            0.0,
            (
                group_fsync_window_ms
                if group_fsync_window_ms is not None
                else self.GROUP_FSYNC_WINDOW_MS
            )
            / 1000.0,
        )
        self._group_max_records = max(1, int(group_fsync_max_records))
        self._group_max_bytes = max(1, int(group_fsync_max_bytes))
        self._pending_records = 0
        self._pending_bytes = 0
        self._sequence = 0
        self._durable_sequence = 0
        self._dirty = False
        self._closed = False
        self._fsync_error: Exception | None = None
        self._flusher: threading.Thread | None = None
        self.path.touch(exist_ok=True)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        if self._group_fsync:
            self._flusher = threading.Thread(
                target=self._fsync_loop,
                name="mdtpdb-dml-wal-fsync",
                daemon=True,
            )
            self._flusher.start()

    # --- payload primitives ------------------------------------------------

    @classmethod
    def _pack_str(cls, value: str | None) -> bytes:
        if value is None:
            return struct.pack(">I", cls.NULL_U32)
        data = str(value).encode("utf-8")
        return struct.pack(">I", len(data)) + data

    @staticmethod
    def _pack_i64(value: int) -> bytes:
        return struct.pack(">q", int(value))

    @classmethod
    def _pack_opt_i64(cls, value: int | None) -> bytes:
        if value is None:
            return b"\x00"
        return b"\x01" + cls._pack_i64(value)

    @classmethod
    def _read_u32(cls, payload: bytes, pos: int) -> tuple[int, int]:
        if pos + 4 > len(payload):
            raise DmlWalError("truncated integer in DML WAL payload")
        return struct.unpack_from(">I", payload, pos)[0], pos + 4

    @classmethod
    def _read_str(cls, payload: bytes, pos: int) -> tuple[str | None, int]:
        length, pos = cls._read_u32(payload, pos)
        if length == cls.NULL_U32:
            return None, pos
        end = pos + length
        if end > len(payload):
            raise DmlWalError("truncated string in DML WAL payload")
        return payload[pos:end].decode("utf-8"), end

    @classmethod
    def _read_i64(cls, payload: bytes, pos: int) -> tuple[int, int]:
        if pos + 8 > len(payload):
            raise DmlWalError("truncated int64 in DML WAL payload")
        return struct.unpack_from(">q", payload, pos)[0], pos + 8

    @classmethod
    def _read_opt_i64(
        cls, payload: bytes, pos: int
    ) -> tuple[int | None, int]:
        if pos >= len(payload):
            raise DmlWalError("truncated optional int64 in DML WAL payload")
        tag = payload[pos]
        pos += 1
        if tag == 0:
            return None, pos
        if tag != 1:
            raise DmlWalError("invalid optional int64 tag in DML WAL payload")
        return cls._read_i64(payload, pos)

    # --- record encoding --------------------------------------------------

    @staticmethod
    def _to_us(value: datetime | None) -> int | None:
        if value is None:
            return None
        return int(value.timestamp() * 1_000_000)

    @staticmethod
    def _from_us(value: int) -> str:
        return datetime.fromtimestamp(
            value / 1_000_000, timezone.utc
        ).isoformat()

    @classmethod
    def _encode_enqueue(cls, job: "DmlJob") -> bytes:
        return b"".join(
            (
                cls._pack_str(job.operation_id),
                cls._pack_str(job.spec.kind),
                cls._pack_str(job.spec.database),
                cls._pack_str(job.spec.schema),
                cls._pack_str(job.spec.table),
                cls._pack_str(job.user),
                cls._pack_str(job.spec.sql),
                cls._pack_opt_i64(cls._to_us(job.enqueued_at)),
            )
        )

    @classmethod
    def _encode_done(cls, job: "DmlJob") -> bytes:
        return b"".join(
            (
                cls._pack_str(job.operation_id),
                cls._pack_str(job.status),
                cls._pack_opt_i64(job.rows_affected),
                cls._pack_str(job.error),
                cls._pack_str(job.error_code),
                cls._pack_opt_i64(cls._to_us(job.finished_at)),
            )
        )

    @classmethod
    def _encode_enqueue_dict(cls, data: dict) -> bytes:
        return b"".join(
            (
                cls._pack_str(data.get("operation_id")),
                cls._pack_str(data.get("kind")),
                cls._pack_str(data.get("database")),
                cls._pack_str(data.get("schema")),
                cls._pack_str(data.get("table")),
                cls._pack_str(data.get("user")),
                cls._pack_str(data.get("sql")),
                cls._pack_opt_i64(
                    int(
                        datetime.fromisoformat(data["enqueued_at"]).timestamp()
                        * 1_000_000
                    )
                    if data.get("enqueued_at")
                    else None
                ),
            )
        )

    @classmethod
    def _decode_enqueue(cls, payload: bytes) -> dict:
        pos = 0
        operation_id, pos = cls._read_str(payload, pos)
        kind, pos = cls._read_str(payload, pos)
        database, pos = cls._read_str(payload, pos)
        schema, pos = cls._read_str(payload, pos)
        table, pos = cls._read_str(payload, pos)
        user, pos = cls._read_str(payload, pos)
        sql, pos = cls._read_str(payload, pos)
        enqueued_us, pos = cls._read_opt_i64(payload, pos)
        if pos != len(payload) or not operation_id:
            raise DmlWalError("invalid enqueue record in DML WAL")
        return {
            "v": cls.VERSION,
            "type": "enqueue",
            "operation_id": operation_id,
            "kind": kind,
            "database": database,
            "schema": schema,
            "table": table,
            "user": user,
            "sql": sql,
            "enqueued_at": (
                cls._from_us(enqueued_us)
                if enqueued_us is not None
                else None
            ),
        }

    @classmethod
    def _decode_done(cls, payload: bytes) -> dict:
        pos = 0
        operation_id, pos = cls._read_str(payload, pos)
        status, pos = cls._read_str(payload, pos)
        rows_affected, pos = cls._read_opt_i64(payload, pos)
        error, pos = cls._read_str(payload, pos)
        error_code, pos = cls._read_str(payload, pos)
        finished_us, pos = cls._read_opt_i64(payload, pos)
        if pos != len(payload) or not operation_id:
            raise DmlWalError("invalid done record in DML WAL")
        return {
            "v": cls.VERSION,
            "type": "done",
            "operation_id": operation_id,
            "status": status,
            "rows_affected": rows_affected,
            "error": error,
            "error_code": error_code,
            "finished_at": (
                cls._from_us(finished_us)
                if finished_us is not None
                else None
            ),
        }

    @classmethod
    def _frame(cls, kind: int, payload: bytes) -> bytes:
        header = cls.HEADER.pack(
            cls.MAGIC,
            cls.VERSION,
            kind,
            0,
            len(payload),
            zlib.crc32(payload) & 0xFFFFFFFF,
        )
        return header + payload

    # --- append / durability ----------------------------------------------

    def _append(self, kind: int, payload: bytes) -> None:
        frame = self._frame(kind, payload)
        with self._condition:
            if self._closed:
                raise DmlWalError("DML WAL is closed")
            with self.path.open("ab") as handle:
                handle.write(frame)
                handle.flush()

            self._sequence += 1
            sequence = self._sequence
            self._pending_records += 1
            self._pending_bytes += len(frame)
            if not self._group_fsync:
                with self.path.open("r+b") as handle:
                    os.fsync(handle.fileno())
                self._durable_sequence = sequence
                return

            self._dirty = True
            self._condition.notify_all()
            while self._durable_sequence < sequence:
                if self._fsync_error is not None:
                    raise DmlWalError(
                        f"cannot fsync DML WAL: {self._fsync_error}"
                    ) from self._fsync_error
                if self._closed:
                    raise DmlWalError("DML WAL is closed")
                self._condition.wait()

    def _fsync_loop(self) -> None:
        while True:
            with self._condition:
                while not self._dirty and not self._closed:
                    self._condition.wait()
                if self._closed and not self._dirty:
                    return
                deadline = time.monotonic() + self._group_window
                while self._dirty and not self._closed:
                    if (
                        self._pending_records >= self._group_max_records
                        or self._pending_bytes >= self._group_max_bytes
                    ):
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(remaining)
                target = self._sequence
                self._pending_records = 0
                self._pending_bytes = 0
                self._dirty = False
                # Hold the lock through fsync so compact/reset cannot replace
                # the file between the write and its durability barrier.
                try:
                    with self.path.open("r+b") as handle:
                        handle.flush()
                        os.fsync(handle.fileno())
                except Exception as exc:  # surfaced by waiting submitters
                    self._fsync_error = exc
                    self._condition.notify_all()
                    return
                self._durable_sequence = max(
                    self._durable_sequence, target
                )
                self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        if self._flusher is not None:
            self._flusher.join(timeout=10)
        if self._dirty:
            try:
                with self.path.open("r+b") as handle:
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                pass

    def append_enqueue(self, job: "DmlJob") -> None:
        self._append(self.TYPE_ENQUEUE, self._encode_enqueue(job))

    def append_done(self, job: "DmlJob") -> None:
        self._append(self.TYPE_DONE, self._encode_done(job))

    # --- reading / recovery ----------------------------------------------

    def _pending_unlocked(self) -> list[dict]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return []
        pending: dict[str, dict] = {}
        with self.path.open("rb") as handle:
            first = handle.read(len(self.MAGIC))
            if first != self.MAGIC:
                raise DmlWalError(
                    f"unsupported DML WAL format at {self.path}; "
                    "binary v2 expected"
                )
            handle.seek(0)
            while True:
                header = handle.read(self.HEADER.size)
                if not header:
                    break
                if len(header) != self.HEADER.size:
                    raise DmlWalError(
                        f"truncated DML WAL header at {self.path}"
                    )
                magic, version, kind, flags, length, checksum = (
                    self.HEADER.unpack(header)
                )
                if magic != self.MAGIC or version != self.VERSION:
                    raise DmlWalError(
                        f"unsupported DML WAL record at {self.path}"
                    )
                if flags != 0:
                    raise DmlWalError(
                        f"unsupported DML WAL flags at {self.path}"
                    )
                payload = handle.read(length)
                if len(payload) != length:
                    raise DmlWalError(
                        f"truncated DML WAL payload at {self.path}"
                    )
                if (zlib.crc32(payload) & 0xFFFFFFFF) != checksum:
                    raise DmlWalError(
                        f"corrupt DML WAL checksum at {self.path}"
                    )
                if kind == self.TYPE_ENQUEUE:
                    data = self._decode_enqueue(payload)
                    pending[data["operation_id"]] = data
                elif kind == self.TYPE_DONE:
                    data = self._decode_done(payload)
                    pending.pop(data["operation_id"], None)
                else:
                    raise DmlWalError(
                        f"unknown DML WAL record type at {self.path}"
                    )
        return list(pending.values())

    def pending(self) -> list[dict]:
        with self._lock:
            return self._pending_unlocked()

    def reset(self) -> Path | None:
        """Archive the current WAL and start a fresh, empty one."""
        with self._lock:
            archive = None
            if self.path.exists() and self.path.stat().st_size > 0:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                archive = self.path.with_name(
                    f"{self.path.name}.reset-{stamp}-{uuid.uuid4().hex[:6]}"
                )
                os.replace(self.path, archive)
            self.path.touch()
            self._pending_records = 0
            self._pending_bytes = 0
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            try:
                with self.path.open("r+b") as handle:
                    os.fsync(handle.fileno())
                dir_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            return archive

    def compact(self) -> None:
        """Rewrite the WAL with only still-pending enqueue records."""
        with self._lock:
            pending = self._pending_unlocked()
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            if not pending:
                temp.write_bytes(b"")
                os.replace(temp, self.path)
                self._pending_records = 0
                self._pending_bytes = 0
                return
            with temp.open("wb") as handle:
                for data in pending:
                    handle.write(
                        self._frame(
                            self.TYPE_ENQUEUE,
                            self._encode_enqueue_dict(data),
                        )
                    )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)
            self._pending_records = 0
            self._pending_bytes = 0


class DmlQueue:
    """Per-table DML workers with a global concurrency limit.

    Jobs for one table stay ordered and execute serially; jobs for different
    tables may execute in parallel.  ``max_parallel_workers`` caps the number
    of table workers, while ``maxsize`` bounds the number of queued (not
    currently running) jobs.
    """

    def __init__(
        self,
        execute: Callable[[DmlJob], int | None],
        *,
        batch_execute: Callable[[list[DmlJob]], list[int | None]] | None = None,
        insert_batch_max: int = 32,
        insert_batch_wait_ms: float = 0,
        history_limit: int = 500,
        wal: DmlWal | None = None,
        maxsize: int = 100,
        max_parallel_workers: int = 4,
        cancel_running: Callable[[str], bool] | None = None,
    ) -> None:
        self._execute = execute
        self._cancel_running = cancel_running
        self._batch_execute = batch_execute
        self._insert_batch_max = max(1, insert_batch_max)
        self._insert_batch_wait = max(0.0, insert_batch_wait_ms / 1000.0)
        self._history_limit = history_limit
        self._wal = wal
        self._maxsize = max(1, maxsize)
        self._max_parallel_workers = max(1, max_parallel_workers)
        self._jobs: OrderedDict[str, DmlJob] = OrderedDict()
        self._lock = threading.Lock()
        self._reset_lock = threading.RLock()
        self._condition = threading.Condition()
        self._accepting = True
        self._pause_count = 0
        self._generation = 0
        self._stopped = False
        self._started = False
        self._queued_count = 0
        self._tables: dict[tuple[str, ...], deque[DmlJob]] = {}
        self._active_keys: set[tuple[str, ...]] = set()
        self._active_jobs: list[DmlJob] = []
        self._worker_threads: list[threading.Thread] = []
        self._wal_error_count = 0
        self._wal_errors: deque[dict] = deque(maxlen=50)
        self._scheduler_thread = threading.Thread(
            target=self._scheduler,
            name="mdtpdb-dml-scheduler",
            daemon=True,
        )

    @staticmethod
    def _table_key(spec: DmlSpec) -> tuple[str, ...]:
        return tuple(part.lower() for part in spec.parts)

    def start(self) -> None:
        with self._condition:
            if self._started or self._stopped:
                return
            self._started = True
        self._scheduler_thread.start()

    def stop(self) -> None:
        with self._condition:
            if self._stopped:
                return
            self._stopped = True
            self._condition.notify_all()
        if self._started:
            self._scheduler_thread.join(timeout=10)
        for worker in list(self._worker_threads):
            worker.join(timeout=10)
        if self._wal is not None:
            self._wal.close()

    def submit(self, spec: DmlSpec, user: str | None) -> DmlJob:
        with self._reset_lock:
            if not self._accepting:
                raise RewriteError(
                    "DML queue is being reset; retry the statement", "55000"
                )
            job = DmlJob(
                operation_id="dml_" + uuid.uuid4().hex[:16],
                spec=spec,
                user=user,
            )
            job.generation = self._generation
            if self._wal is not None:
                self._wal.append_enqueue(job)

        # The WAL record is durable before we wait for an in-memory slot.
        with self._condition:
            while self._queued_count >= self._maxsize and not self._stopped:
                self._condition.wait()
            if self._stopped or not self._accepting:
                self._cancel_queued(
                    job, "canceled by DML WAL reset"
                )
                return job
            if job.generation != self._generation:
                self._cancel_queued(
                    job, "canceled by DML WAL reset"
                )
                return job
            with self._lock:
                self._jobs[job.operation_id] = job
            self._tables.setdefault(self._table_key(spec), deque()).append(job)
            self._queued_count += 1
            self._condition.notify_all()
        return job

    def _cancel_queued(self, job: DmlJob, reason: str) -> None:
        job.status = "failed"
        job.error_code = "55000"
        job.error = reason
        job.finished_at = datetime.now(timezone.utc)
        job.done.set()

    def pause(self, timeout: float | None = None) -> None:
        """Stop starting new table work and wait for active jobs to finish.

        Jobs already running are allowed to complete. Queued jobs stay queued;
        new submissions are still accepted into the durable queue. The caller
        must call :meth:`resume`. This is used by the snapshot barrier: the
        snapshot point is the moment ``pause`` returns.
        """
        with self._condition:
            if self._stopped:
                raise RewriteError("DML queue is stopped", "55000")
            self._pause_count += 1
            self._condition.notify_all()
            deadline = (
                time.monotonic() + float(timeout)
                if timeout is not None
                else None
            )
            try:
                while self._active_jobs:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise RewriteError(
                                "cannot pause DML queue: a DML job is still "
                                "running; retry later",
                                "55000",
                            )
                        self._condition.wait(min(remaining, 0.25))
                    else:
                        self._condition.wait()
            except Exception:
                self._pause_count = max(0, self._pause_count - 1)
                self._condition.notify_all()
                raise

    def resume(self) -> None:
        """Allow queued table work to start again after a snapshot barrier."""
        with self._condition:
            self._pause_count = max(0, self._pause_count - 1)
            self._condition.notify_all()

    def _scheduler(self) -> None:
        while True:
            with self._condition:
                while True:
                    if self._stopped:
                        return
                    if self._pause_count or not self._accepting:
                        self._condition.wait()
                        continue
                    if len(self._active_keys) >= self._max_parallel_workers:
                        self._condition.wait()
                        continue
                    key = next(
                        (
                            candidate
                            for candidate, jobs in self._tables.items()
                            if jobs and candidate not in self._active_keys
                        ),
                        None,
                    )
                    if key is None:
                        self._condition.wait()
                        continue
                    self._active_keys.add(key)
                    worker = threading.Thread(
                        target=self._table_worker,
                        args=(key,),
                        name=f"mdtpdb-dml-{'.'.join(key)}",
                        daemon=True,
                    )
                    self._worker_threads.append(worker)
                    worker.start()
                    break

    def reset_wal(self, timeout: float = 30.0) -> dict:
        """Discard queued DML and archive the WAL after an operator reset.

        Running table workers are allowed to finish their current batch;
        queued jobs in every table queue are failed.  New submissions are
        rejected while the reset is in progress.
        """
        archived = None
        canceled = 0
        with self._reset_lock:
            if self._stopped:
                raise RewriteError("DML queue is stopped", "55000")
            if not self._accepting:
                raise RewriteError(
                    "DML WAL reset is already in progress", "55000"
                )
            self._accepting = False
            self._generation += 1
            with self._condition:
                for jobs in self._tables.values():
                    while jobs:
                        item = jobs.popleft()
                        self._queued_count = max(0, self._queued_count - 1)
                        self._cancel_queued(
                            item, "canceled by DML WAL reset"
                        )
                        canceled += 1
                self._condition.notify_all()

        with self._condition:
            deadline = time.monotonic() + timeout
            while self._active_jobs:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    with self._reset_lock:
                        self._accepting = True
                    raise RewriteError(
                        "cannot reset DML WAL: a DML job is still running; "
                        "retry later",
                        "55000",
                    )
                self._condition.wait(min(remaining, 0.25))

        with self._reset_lock:
            if self._wal is not None:
                archived = self._wal.reset()
            self._accepting = True
            with self._condition:
                self._condition.notify_all()
        return {
            "status": "reset",
            "archived_path": str(archived) if archived is not None else None,
            "canceled_jobs": canceled,
        }

    def recover(self, loader: Callable[[dict], DmlSpec]) -> int:
        """Re-queue jobs left in the WAL after a crash/restart."""
        if self._wal is None:
            return 0
        recovered = 0
        for record in self._wal.pending():
            try:
                spec = loader(record)
                job = DmlJob(
                    operation_id=record["operation_id"],
                    spec=spec,
                    user=record.get("user"),
                )
            except Exception:
                continue
            with self._condition:
                while self._queued_count >= self._maxsize and not self._stopped:
                    self._condition.wait()
                if self._stopped:
                    break
                with self._lock:
                    if job.operation_id in self._jobs:
                        continue
                    self._jobs[job.operation_id] = job
                self._tables.setdefault(
                    self._table_key(spec), deque()
                ).append(job)
                self._queued_count += 1
                self._condition.notify_all()
            recovered += 1
        return recovered

    def cancel(self, operation_id: str) -> dict:
        """Cancel a queued/running DML job by operation id."""
        operation_id = str(operation_id)
        queued = None
        running = False
        with self._condition:
            job = self._jobs.get(operation_id)
            if job is None:
                return {
                    "operation_id": operation_id,
                    "cancelled": False,
                    "status": None,
                    "error": "DML operation not found",
                }
            if job.status in ("succeeded", "failed", "cancelled"):
                return {
                    "operation_id": operation_id,
                    "cancelled": False,
                    "status": job.status,
                    "error": job.error,
                }
            if job.status == "queued":
                jobs = self._tables.get(self._table_key(job.spec))
                if jobs is not None and job in jobs:
                    jobs.remove(job)
                    self._queued_count = max(0, self._queued_count - 1)
                    job.cancel_requested = True
                    job.status = "cancelled"
                    job.error_code = "57014"
                    job.error = "canceled by user"
                    job.finished_at = datetime.now(timezone.utc)
                    job.done.set()
                    queued = job
                    self._condition.notify_all()
                else:
                    # Already selected into a batch; the coordinator may not
                    # have registered the operation yet, so treat it as a
                    # running cancellation request.
                    job.cancel_requested = True
                    running = True
            elif job.status == "running":
                job.cancel_requested = True
                running = True
            else:
                return {
                    "operation_id": operation_id,
                    "cancelled": False,
                    "status": job.status,
                    "error": job.error,
                }
        if queued is not None:
            if self._wal is not None:
                try:
                    self._wal.append_done(queued)
                    self._wal.compact()
                except Exception as exc:
                    self._record_wal_error(
                        "done", queued.operation_id, exc
                    )
            self._prune()
            return {
                "operation_id": operation_id,
                "cancelled": True,
                "status": queued.status,
                "error": queued.error,
            }
        if running:
            callback = self._cancel_running
            if callback is None:
                with self._condition:
                    job.cancel_requested = False
                return {
                    "operation_id": operation_id,
                    "cancelled": False,
                    "status": "running",
                    "error": "running DML cancellation is not available",
                }
            try:
                signalled = bool(callback(operation_id))
            except Exception:
                with self._condition:
                    job.cancel_requested = False
                raise
            if not signalled:
                with self._condition:
                    job.cancel_requested = False
                return {
                    "operation_id": operation_id,
                    "cancelled": False,
                    "status": "running",
                    "error": "DML worker did not report an active operation",
                }
            return {
                "operation_id": operation_id,
                "cancelled": True,
                "status": "running",
                "error": None,
            }
        return {
            "operation_id": operation_id,
            "cancelled": False,
            "status": None,
            "error": "DML operation is not cancellable",
        }

    def queued_ahead(self, job: DmlJob) -> int:
        with self._lock:
            return sum(
                1
                for candidate in self._jobs.values()
                if candidate.status == "queued"
                and candidate.enqueued_at < job.enqueued_at
            )

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [job.row() for job in self._jobs.values()]

    def active_queries(self) -> list[dict]:
        """Running DML jobs with their SQL text for mdp.active_queries."""
        with self._lock:
            rows = []
            for job in self._jobs.values():
                if job.status != "running":
                    continue
                rows.append(
                    {
                        "operation_id": job.operation_id,
                        "kind": job.spec.kind,
                        "database": job.spec.database,
                        "schema": job.spec.schema,
                        "table": job.spec.table,
                        "user": job.user,
                        "status": job.status,
                        "sql": job.spec.sql,
                        "enqueued_at": job.enqueued_at,
                        "started_at": job.started_at,
                    }
                )
            return rows

    def job_row(self, operation_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(operation_id)
            return job.row() if job is not None else None

    def has_pending(self) -> bool:
        """True while a permanent DML job is queued or running."""
        with self._lock:
            return any(
                job.status in ("queued", "running")
                for job in self._jobs.values()
            )

    def _table_worker(self, key: tuple[str, ...]) -> None:
        try:
            while True:
                batch: list[DmlJob] = []
                with self._condition:
                    while self._pause_count and not self._stopped:
                        self._condition.wait()
                    if self._stopped:
                        return
                    jobs = self._tables.get(key)
                    if not jobs:
                        return
                    job = jobs.popleft()
                    self._queued_count = max(0, self._queued_count - 1)
                    self._condition.notify_all()
                    if (
                        job.generation != self._generation
                        or not self._accepting
                    ):
                        self._cancel_queued(
                            job, "canceled by DML WAL reset"
                        )
                        continue

                    self._active_jobs.append(job)
                    batch = [job]
                    if (
                        self._batch_execute is not None
                        and job.spec.kind == "insert"
                    ):
                        deadline = time.monotonic() + self._insert_batch_wait
                        while len(batch) < self._insert_batch_max:
                            if jobs:
                                candidate = jobs[0]
                                if (
                                    candidate.generation == self._generation
                                    and candidate.spec.kind == "insert"
                                    and candidate.spec.parts == job.spec.parts
                                ):
                                    jobs.popleft()
                                    self._queued_count = max(
                                        0, self._queued_count - 1
                                    )
                                    self._condition.notify_all()
                                    self._active_jobs.append(candidate)
                                    batch.append(candidate)
                                    continue
                                if candidate.spec.kind != "insert":
                                    break
                            if self._insert_batch_wait <= 0:
                                break
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            self._condition.wait(remaining)

                    for item in batch:
                        item.status = "running"
                        item.started_at = datetime.now(timezone.utc)
                self._execute_batch(batch)
        finally:
            with self._condition:
                current = threading.current_thread()
                if current in self._worker_threads:
                    self._worker_threads.remove(current)
                self._active_keys.discard(key)
                self._condition.notify_all()

    def _record_wal_error(
        self,
        phase: str,
        operation_id: str | None,
        exc: Exception,
    ) -> None:
        entry = {
            "phase": phase,
            "operation_id": operation_id,
            "error": str(exc),
            "at": datetime.now(timezone.utc),
        }
        with self._lock:
            self._wal_error_count += 1
            self._wal_errors.append(entry)
        log.exception(
            "dml: WAL %s failed%s: %s",
            phase,
            f" for {operation_id}" if operation_id else "",
            exc,
        )

    def wal_status(self) -> dict:
        """Expose DML WAL write/compaction failures for diagnostics."""
        with self._lock:
            last = self._wal_errors[-1] if self._wal_errors else {}
            return {
                "wal_enabled": self._wal is not None,
                "wal_path": str(self._wal.path) if self._wal is not None else None,
                "error_count": self._wal_error_count,
                "last_phase": last.get("phase"),
                "last_operation_id": last.get("operation_id"),
                "last_error": last.get("error"),
                "last_error_at": last.get("at"),
            }

    def _execute_batch(self, batch: list[DmlJob]) -> None:
        try:
            if len(batch) > 1 and self._batch_execute is not None:
                results = self._batch_execute(batch)
                if len(results) != len(batch):
                    raise RuntimeError("batch executor returned wrong row count")
                for item, rows in zip(batch, results):
                    item.rows_affected = rows
                    item.status = "succeeded"
            else:
                for item in batch:
                    item.rows_affected = self._execute(item)
                    item.status = "succeeded"
        except RewriteError as exc:
            for item in batch:
                if item.cancel_requested:
                    item.status = "cancelled"
                    item.error_code = "57014"
                    item.error = "canceled by user"
                else:
                    item.status = "failed"
                    item.error_code = exc.code
                    item.error = str(exc)
        except Exception as exc:  # the error is exposed in mdp.dml_queue
            for item in batch:
                if item.cancel_requested:
                    item.status = "cancelled"
                    item.error_code = "57014"
                    item.error = "canceled by user"
                else:
                    item.status = "failed"
                    item.error_code = "XX000"
                    item.error = str(exc)
        finally:
            finished = datetime.now(timezone.utc)
            for item in batch:
                item.finished_at = finished
                if self._wal is not None:
                    try:
                        self._wal.append_done(item)
                    except Exception as exc:
                        self._record_wal_error(
                            "done",
                            item.operation_id,
                            exc,
                        )
                item.done.set()
            if self._wal is not None:
                try:
                    self._wal.compact()
                except Exception as exc:
                    self._record_wal_error("compact", None, exc)
            self._prune()
            with self._condition:
                self._active_jobs = [
                    item for item in self._active_jobs if item not in batch
                ]
                self._condition.notify_all()

    def _prune(self) -> None:
        with self._lock:
            completed = [
                job
                for job in self._jobs.values()
                if job.status in ("succeeded", "failed", "cancelled")
            ]
            excess = len(completed) - self._history_limit
            for job in completed[: max(0, excess)]:
                self._jobs.pop(job.operation_id, None)
