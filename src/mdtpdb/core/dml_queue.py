"""Asynchronous DML queue.

Permanent-table ``INSERT``/``UPDATE``/``DELETE`` cannot be executed in the
read-only session query path: the parent process owns the catalog and the
parquet manifest.  The PG frontend validates the statement, puts a typed job
on this queue and returns immediately.  One parent-side worker executes jobs
serially so writes to one table cannot interleave.

Accepted jobs are appended to a small fsync-backed WAL before they enter the
in-memory dispatcher.  The WAL is replayed at startup; the dispatcher itself is
bounded and blocks new submitters while it is full.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import sqlglot
from sqlglot import exp

from mdtpdb.catalog.metadata import Metadata, TableMetadata
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError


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


def _lookup(mapping: dict, name: str):
    value = mapping.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    return next(
        (value for key, value in mapping.items() if key.lower() == lowered),
        None,
    )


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


def _table_name(target: exp.Expression) -> str:
    if isinstance(target, exp.Schema):
        target = target.this
    if not isinstance(target, exp.Table):
        raise RewriteError("DML target must be a table", "42601")
    return target.name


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

    db = _lookup(metadata.databases, database_name) if database_name else None
    if db is None:
        return None
    schema_obj = _lookup(db.schemas, schema_name)
    if schema_obj is None:
        return None
    table = _lookup(schema_obj.tables, table_name)
    if table is None:
        # A temp table is not in the catalog: let the session's native path
        # handle it.  An unknown permanent table will fail there with 42P01.
        return None
    if not table.files:
        raise RewriteError(
            "permanent DML requires a managed table with a file manifest; "
            "external and S3 tables are read-only",
            "0A000",
        )

    PermissionChecker(metadata, user).check(
        (kind.upper(),), db, schema_obj, table
    )
    return [db.name, schema_obj.name, table.name], table


def parse_dml(
    sql: str,
    metadata: Metadata,
    user: str | None,
    database_hint: str | None = None,
) -> DmlSpec | None:
    """Parse and validate a basic permanent-table DML statement.

    Returns None for non-DML SQL.  The supported surface is intentionally
    small: one INSERT/UPDATE/DELETE, no RETURNING and no ON CONFLICT.
    """
    text = sql.strip()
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

    target_columns: list[str] = []
    source = None
    if kind == "insert":
        target = expression.this
        if isinstance(target, exp.Schema):
            target_columns = [column.name for column in target.expressions]
        source = expression.expression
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


class DmlWalError(RuntimeError):
    """The WAL is corrupt or cannot be written."""


class DmlWal:
    """Append-only, fsync-backed ingress log for accepted DML jobs."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.path.touch(exist_ok=True)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _crc(data: dict) -> str:
        encoded = json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _append(self, data: dict) -> None:
        record = {"data": data, "crc": self._crc(data)}
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())

    def append_enqueue(self, job: "DmlJob") -> None:
        self._append(
            {
                "v": 1,
                "type": "enqueue",
                "operation_id": job.operation_id,
                "kind": job.spec.kind,
                "database": job.spec.database,
                "schema": job.spec.schema,
                "table": job.spec.table,
                "user": job.user,
                "sql": job.spec.sql,
                "enqueued_at": job.enqueued_at.isoformat(),
            }
        )

    def append_done(self, job: "DmlJob") -> None:
        self._append(
            {
                "v": 1,
                "type": "done",
                "operation_id": job.operation_id,
                "status": job.status,
                "rows_affected": job.rows_affected,
                "error": job.error,
                "error_code": job.error_code,
                "finished_at": (
                    job.finished_at.isoformat()
                    if job.finished_at is not None
                    else None
                ),
            }
        )

    def _pending_unlocked(self) -> list[dict]:
        if not self.path.exists():
            return []
        pending: dict[str, dict] = {}
        with self.path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    data = record["data"]
                    expected = record["crc"]
                except (KeyError, TypeError, json.JSONDecodeError) as exc:
                    raise DmlWalError(
                        f"corrupt DML WAL at {self.path}:{line_number}: {exc}"
                    ) from exc
                if self._crc(data) != expected:
                    raise DmlWalError(
                        f"corrupt DML WAL checksum at "
                        f"{self.path}:{line_number}"
                    )
                operation_id = data.get("operation_id")
                if not operation_id:
                    raise DmlWalError(
                        f"corrupt DML WAL record at "
                        f"{self.path}:{line_number}: no operation_id"
                    )
                if data.get("type") == "enqueue":
                    pending[operation_id] = data
                elif data.get("type") == "done":
                    pending.pop(operation_id, None)
                else:
                    raise DmlWalError(
                        f"unknown DML WAL record type at "
                        f"{self.path}:{line_number}"
                    )
        return list(pending.values())

    def pending(self) -> list[dict]:
        with self._lock:
            return self._pending_unlocked()

    def reset(self) -> Path | None:
        """Archive the current WAL and start a fresh, empty one.

        The old file is never deleted: it is renamed next to the live WAL so an
        operator can inspect it after an emergency reset.
        """
        with self._lock:
            archive = None
            if self.path.exists() and self.path.stat().st_size > 0:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                archive = self.path.with_name(
                    f"{self.path.name}.reset-{stamp}-{uuid.uuid4().hex[:6]}"
                )
                os.replace(self.path, archive)
            self.path.touch()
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
            if not pending:
                self.path.write_text("", encoding="utf-8")
                return
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            with temp.open("w", encoding="utf-8", newline="\n") as handle:
                for data in pending:
                    record = {"data": data, "crc": self._crc(data)}
                    handle.write(
                        json.dumps(
                            record,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)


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
    ) -> None:
        self._execute = execute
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
        self._generation = 0
        self._stopped = False
        self._started = False
        self._queued_count = 0
        self._tables: dict[tuple[str, ...], deque[DmlJob]] = {}
        self._active_keys: set[tuple[str, ...]] = set()
        self._active_jobs: list[DmlJob] = []
        self._worker_threads: list[threading.Thread] = []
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

    def _scheduler(self) -> None:
        while True:
            with self._condition:
                while True:
                    if self._stopped:
                        return
                    if not self._accepting:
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
                item.status = "failed"
                item.error_code = exc.code
                item.error = str(exc)
        except Exception as exc:  # the error is exposed in mdp.dml_queue
            for item in batch:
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
                    except Exception:
                        pass
                item.done.set()
            if self._wal is not None:
                try:
                    self._wal.compact()
                except Exception:
                    pass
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
                if job.status in ("succeeded", "failed")
            ]
            excess = len(completed) - self._history_limit
            for job in completed[: max(0, excess)]:
                self._jobs.pop(job.operation_id, None)
