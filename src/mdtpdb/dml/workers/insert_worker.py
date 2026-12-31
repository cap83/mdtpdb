# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Separate process for permanent INSERT execution.

The coordinator keeps the DML WAL/queue and catalog commit. It sends a metadata
snapshot, INSERT jobs and a prepared parquet destination to this worker. The
worker evaluates the INSERT statements in DuckDB and writes the output file;
it never opens the catalog DB or changes a manifest.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import threading
from pathlib import Path

import duckdb
import zmq

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.codec import decode_metadata
from mdtpdb.catalog.api.protocol import decode_request, encode_request
from mdtpdb.dml.workers.cancellation import DmlCancelled, watch_cancellation
from mdtpdb.dml.workers.local_executor import LocalDmlExecutor
from mdtpdb.dml.workers.reorder import (
    execute_partitioned_reorder_payload,
    execute_reorder_payload,
)
from mdtpdb.dml.scheduler.queue import DmlJob, parse_dml
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
)
from mdtpdb.runtime.process_job import ProcessJob
from mdtpdb.runtime.process_watchdog import start_parent_watchdog
from mdtpdb.runtime.worker_limits import (
    configure_duckdb_connection,
    make_worker_temp_directory,
    remove_worker_temp_directory,
)
from mdtpdb.dml.workers.partitioned_copy import copy_partitioned_insert
from mdtpdb.storage.ingestion.duckdb_copy import copy_query_to_parquet
from mdtpdb.runtime.duckdb_profile import start_duckdb_profile


class InsertWorkerError(RuntimeError):
    """The INSERT worker is unavailable or rejected a job."""


def _parse_insert_jobs(metadata, raw_jobs, executor) -> tuple[object, list[DmlJob]]:
    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise ValueError("insert worker requires a non-empty jobs list")
    jobs: list[DmlJob] = []
    table = None
    for item in raw_jobs:
        if not isinstance(item, dict):
            raise ValueError("insert job must be an object")
        sql = item.get("sql")
        if not isinstance(sql, str) or not sql:
            raise ValueError("insert job SQL is required")
        user = item.get("user")
        database = item.get("database")
        operation_id = item.get("operation_id")
        spec = parse_dml(
            sql,
            metadata,
            user,
            database,
            temp_tables=None,
        )
        if spec is None or spec.kind != "insert":
            raise CatalogError("worker received a non-INSERT DML job")
        found = executor._dml_table(spec.parts)
        if found is None:
            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )
        if table is None:
            table = found
        elif getattr(found, "id", None) != getattr(table, "id", None):
            raise CatalogError("insert batch targets multiple tables")
        jobs.append(
            DmlJob(
                operation_id=str(operation_id or ""),
                spec=spec,
                user=user,
            )
        )
    return table, jobs


def _open_insert_connection(
    *,
    memory_limit_mb: int,
    threads: int,
    temp_directory: str | None,
):
    connection = duckdb.connect(":memory:")
    configure_duckdb_connection(
        connection,
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    return connection


def execute_insert_batch_payload(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
    cancel_event=None,
    profile_path: str | None = None,
) -> list[int]:
    """Execute one INSERT batch and write one prepared parquet file."""
    file_path = payload.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        raise ValueError("insert worker requires a prepared file path")
    metadata = decode_metadata(payload.get("metadata"))
    executor = LocalDmlExecutor(
        lambda: metadata,
        parquet_compression=parquet_compression,
    )
    table, jobs = _parse_insert_jobs(
        metadata,
        payload.get("jobs"),
        executor,
    )
    connection = _open_insert_connection(
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    if profile_path:
        start_duckdb_profile(connection, profile_path)
    try:
        with watch_cancellation(connection, cancel_event):
            if len(jobs) == 1:
                view = executor.create_insert_view(
                    connection,
                    jobs,
                    table,
                    view_name="__dmp_insert_view",
                )
                export_sql = executor.insert_export_sql(
                    f"SELECT * FROM {executor._q(view)}",
                    table,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise DmlCancelled("DML operation canceled")
                counts = [
                    copy_query_to_parquet(
                        connection,
                        export_sql,
                        file_path,
                        compression=parquet_compression,
                    )
                ]
            else:
                counts = executor.execute_insert_jobs(
                    connection, jobs, table
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise DmlCancelled("DML operation canceled")
                export_sql = executor.insert_export_sql(
                    "SELECT * FROM __dmp_insert",
                    table,
                )
                copy_query_to_parquet(
                    connection,
                    export_sql,
                    file_path,
                    compression=parquet_compression,
                )
    finally:
        connection.close()
    return counts


def execute_partitioned_insert_payload(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
    cancel_event=None,
    profile_path: str | None = None,
) -> dict:
    """Execute INSERT jobs and stage per-partition parquet files."""
    staging_dir = payload.get("staging_dir")
    operation_id = str(payload.get("operation_id") or "")
    if not staging_dir or not operation_id:
        raise ValueError(
            "partitioned insert requires staging_dir and operation_id"
        )
    metadata = decode_metadata(payload.get("metadata"))
    executor = LocalDmlExecutor(
        lambda: metadata,
        parquet_compression=parquet_compression,
    )
    table, jobs = _parse_insert_jobs(
        metadata,
        payload.get("jobs"),
        executor,
    )
    connection = _open_insert_connection(
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    if profile_path:
        start_duckdb_profile(connection, profile_path)
    try:
        auto_capable = (
            table.partition_strategy == "range"
            and bool(table.partition_interval)
        )
        with watch_cancellation(connection, cancel_event):
            if len(jobs) == 1 and not auto_capable:
                view = executor.create_insert_view(
                    connection,
                    jobs,
                    table,
                    view_name="__dmp_insert_view",
                )
                export_sql = executor.insert_export_sql(
                    f"SELECT * FROM {executor._q(view)}",
                    table,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise DmlCancelled("DML operation canceled")
                result = copy_partitioned_insert(
                    connection,
                    table,
                    export_sql,
                    staging_dir,
                    operation_id=operation_id,
                    parquet_compression=parquet_compression,
                )
                counts = [int(result.get("rows") or 0)]
            else:
                counts = executor.execute_insert_jobs(
                    connection, jobs, table
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise DmlCancelled("DML operation canceled")
                export_sql = executor.insert_export_sql(
                    "SELECT * FROM __dmp_insert",
                    table,
                )
                result = copy_partitioned_insert(
                    connection,
                    table,
                    export_sql,
                    staging_dir,
                    operation_id=operation_id,
                    parquet_compression=parquet_compression,
                )
    finally:
        connection.close()
    result["rows"] = counts
    return result


def execute_dml_rewrite_payload(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
    cancel_event=None,
    profile_path: str | None = None,
) -> dict:
    """Run a non-partitioned UPDATE/DELETE and prepare staged files."""
    metadata = decode_metadata(payload.get("metadata"))
    raw_job = payload.get("job")
    if not isinstance(raw_job, dict):
        raise ValueError("rewrite job must be an object")
    sql = raw_job.get("sql")
    if not isinstance(sql, str) or not sql:
        raise ValueError("rewrite job SQL is required")
    user = raw_job.get("user")
    database = raw_job.get("database")
    operation_id = str(raw_job.get("operation_id") or "")
    spec = parse_dml(
        sql,
        metadata,
        user,
        database,
        temp_tables=None,
    )
    if spec is None or spec.kind not in ("update", "delete"):
        raise CatalogError("worker received a non-UPDATE/DELETE DML job")
    executor = LocalDmlExecutor(
        lambda: metadata,
        file_prefilter=bool(raw_job.get("file_prefilter")),
        parquet_compression=parquet_compression,
    )
    table = executor._dml_table(spec.parts)
    if table is None:
        raise CatalogError(
            f"table '{spec.schema}.{spec.table}' does not exist"
        )
    if table.partition_strategy:
        raise CatalogError(
            "partitioned UPDATE/DELETE is not supported by the worker yet"
        )
    folder = table.location
    if not folder:
        db = metadata.databases.get(spec.database)
        if db is None:
            db = next(
                (
                    candidate
                    for candidate in metadata.databases.values()
                    if candidate.name.lower() == spec.database.lower()
                ),
                None,
            )
        if db is None:
            raise CatalogError(f"database '{spec.database}' does not exist")
        folder = str(Path(db.location) / spec.schema / spec.table)

    connection = duckdb.connect(":memory:")
    configure_duckdb_connection(
        connection,
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    if profile_path:
        start_duckdb_profile(connection, profile_path)
    try:
        with watch_cancellation(connection, cancel_event):
            prepared = executor.prepare_nonpartitioned_dml(
                connection,
                DmlJob(
                    operation_id=operation_id,
                    spec=spec,
                    user=user,
                ),
                table,
                Path(folder),
            )
    finally:
        connection.close()
    if cancel_event is not None and cancel_event.is_set():
        raise DmlCancelled("DML operation canceled")

    if prepared is None:
        return {"already_applied": True}
    rows, new_files, staged, staging = prepared
    return {
        "already_applied": False,
        "rows": rows,
        "new_files": new_files,
        "staged": [
            {"name": name, "path": str(path)}
            for name, path in staged.items()
        ],
        "staging": str(staging),
    }


def execute_partitioned_dml_payload(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
    cancel_event=None,
    profile_path: str | None = None,
) -> dict:
    """Run a partitioned UPDATE/DELETE and prepare staged files."""
    metadata = decode_metadata(payload.get("metadata"))
    raw_job = payload.get("job")
    if not isinstance(raw_job, dict):
        raise ValueError("partitioned job must be an object")
    sql = raw_job.get("sql")
    if not isinstance(sql, str) or not sql:
        raise ValueError("partitioned job SQL is required")
    user = raw_job.get("user")
    database = raw_job.get("database")
    operation_id = str(raw_job.get("operation_id") or "")
    spec = parse_dml(
        sql,
        metadata,
        user,
        database,
        temp_tables=None,
    )
    if spec is None or spec.kind not in ("update", "delete"):
        raise CatalogError("worker received a non-UPDATE/DELETE DML job")
    executor = LocalDmlExecutor(
        lambda: metadata,
        file_prefilter=bool(raw_job.get("file_prefilter")),
        parquet_compression=parquet_compression,
    )
    table = executor._dml_table(spec.parts)
    if table is None:
        raise CatalogError(
            f"table '{spec.schema}.{spec.table}' does not exist"
        )
    if not table.partition_strategy:
        raise CatalogError("partitioned rewrite requires a partitioned table")
    candidate_names = payload.get("candidate_names") or []
    if not isinstance(candidate_names, list):
        raise ValueError("candidate_names must be a list")
    names = set(str(name) for name in candidate_names)
    candidates = [
        partition
        for partition in table.partitions
        if partition.name in names
    ]
    prefix = f"dml-{operation_id}-"
    if any(
        name.startswith(prefix)
        for partition in table.partitions
        for name in partition.files
    ):
        return {"already_applied": True}
    folder = table.location
    if not folder:
        db = metadata.databases.get(spec.database)
        if db is None:
            db = next(
                (
                    candidate
                    for candidate in metadata.databases.values()
                    if candidate.name.lower() == spec.database.lower()
                ),
                None,
            )
        if db is None:
            raise CatalogError(f"database '{spec.database}' does not exist")
        folder = str(Path(db.location) / spec.schema / spec.table)

    connection = duckdb.connect(":memory:")
    configure_duckdb_connection(
        connection,
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    if profile_path:
        start_duckdb_profile(connection, profile_path)
    try:
        with watch_cancellation(connection, cancel_event):
            rows, replacements, staging = executor.prepare_partitioned_dml(
                connection,
                DmlJob(
                    operation_id=operation_id,
                    spec=spec,
                    user=user,
                ),
                table,
                Path(folder),
                candidates,
            )
    finally:
        connection.close()
    if cancel_event is not None and cancel_event.is_set():
        raise DmlCancelled("DML operation canceled")

    return {
        "already_applied": False,
        "rows": rows,
        "replacements": [
            {
                "partition": partition_name,
                "expected_files": item["expected_files"],
                "new_files": item["new_files"],
                "staged_files": [
                    {"name": name, "path": str(path)}
                    for name, path in item["staged_files"].items()
                ],
                "rows": item["rows"],
                "file_bytes": item["file_bytes"],
                "old_files": item["old_files"],
            }
            for partition_name, item in replacements.items()
        ],
        "staging": str(staging),
    }


def _worker_main(
    ready_queue,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_root: str | None = None,
    cancel_event=None,
) -> None:
    start_parent_watchdog()
    temp_path = make_worker_temp_directory(temp_root, "dml")
    temp_directory = str(temp_path) if temp_path is not None else None
    context = zmq.Context()
    socket = context.socket(zmq.REP)
    socket.setsockopt(zmq.LINGER, 0)
    port = socket.bind_to_random_port("tcp://127.0.0.1")
    ready_queue.put(f"tcp://127.0.0.1:{port}")
    try:
        while True:
            try:
                request = json.loads(socket.recv().decode("utf-8"))
            except Exception as exc:
                response = {"ok": False, "error": f"invalid request: {exc}"}
            else:
                try:
                    envelope = decode_request(request)
                except Exception as exc:
                    response = {"ok": False, "error": f"invalid envelope: {exc}"}
                else:
                    if envelope.op == "stop":
                        socket.send(
                            json.dumps(
                                {
                                    "protocol": 1,
                                    "request_id": envelope.request_id,
                                    "ok": True,
                                }
                            ).encode("utf-8")
                        )
                        break
                    try:
                        if envelope.op == "insert_batch":
                            rows = execute_insert_batch_payload(
                                envelope.payload,
                                memory_limit_mb=memory_limit_mb,
                                threads=threads,
                                parquet_compression=parquet_compression,
                                temp_directory=temp_directory,
                                cancel_event=cancel_event,
                                profile_path=envelope.payload.get("profile_path"),
                            )
                            result = {"rows": rows}
                        elif envelope.op == "partitioned_insert":
                            result = execute_partitioned_insert_payload(
                                envelope.payload,
                                memory_limit_mb=memory_limit_mb,
                                threads=threads,
                                parquet_compression=parquet_compression,
                                temp_directory=temp_directory,
                                cancel_event=cancel_event,
                                profile_path=envelope.payload.get("profile_path"),
                            )
                        elif envelope.op == "dml_rewrite":
                            result = execute_dml_rewrite_payload(
                                envelope.payload,
                                memory_limit_mb=memory_limit_mb,
                                threads=threads,
                                parquet_compression=parquet_compression,
                                temp_directory=temp_directory,
                                cancel_event=cancel_event,
                                profile_path=envelope.payload.get("profile_path"),
                            )
                        elif envelope.op == "partitioned_rewrite":
                            result = execute_partitioned_dml_payload(
                                envelope.payload,
                                memory_limit_mb=memory_limit_mb,
                                threads=threads,
                                parquet_compression=parquet_compression,
                                temp_directory=temp_directory,
                                cancel_event=cancel_event,
                                profile_path=envelope.payload.get("profile_path"),
                            )
                        elif envelope.op == "reorder":
                            result = execute_reorder_payload(
                                envelope.payload,
                                memory_limit_mb=memory_limit_mb,
                                threads=threads,
                                parquet_compression=parquet_compression,
                                temp_directory=temp_directory,
                                cancel_event=cancel_event,
                            )
                        elif envelope.op == "partitioned_reorder":
                            result = execute_partitioned_reorder_payload(
                                envelope.payload,
                                memory_limit_mb=memory_limit_mb,
                                threads=threads,
                                parquet_compression=parquet_compression,
                                temp_directory=temp_directory,
                                cancel_event=cancel_event,
                            )
                        else:
                            raise ValueError(
                                f"unknown DML worker op: {envelope.op}"
                            )
                    except Exception as exc:
                        response = {
                            "protocol": 1,
                            "request_id": envelope.request_id,
                            "ok": False,
                            "error": str(exc),
                        }
                    else:
                        response = {
                            "protocol": 1,
                            "request_id": envelope.request_id,
                            "ok": True,
                            **result,
                        }
            try:
                socket.send(json.dumps(response).encode("utf-8"))
            except Exception:
                break
    finally:
        try:
            socket.close(linger=0)
        except Exception:
            pass
        try:
            context.term()
        except Exception:
            pass
        remove_worker_temp_directory(temp_path)


class InsertWorkerProcess:
    """Coordinator-side handle for the separate INSERT worker process."""

    def __init__(
        self,
        startup_timeout: float = 20.0,
        timeout_ms: int = 86_400_000,
        memory_limit_mb: int = 0,
        threads: int = 0,
        process_memory_mb: int = 0,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        temp_root: str | None = None,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._ready = self._context.Queue()
        self._cancel_event = self._context.Event()
        compression = normalize_parquet_compression(parquet_compression)
        self._process = self._context.Process(
            target=_worker_main,
            args=(
                self._ready,
                memory_limit_mb,
                threads,
                compression,
                temp_root,
                self._cancel_event,
            ),
            name="mdtpdb-dml-insert",
            daemon=True,
        )
        self._process.start()
        self._job = ProcessJob.attach(
            self._process,
            memory_limit_mb=process_memory_mb,
        )
        try:
            self.endpoint = self._ready.get(timeout=startup_timeout)
        except Exception:
            self._process.terminate()
            if self._job is not None:
                self._job.close()
            raise
        # A non-positive timeout means no RPC deadline. ZMQ uses -1 for
        # infinite receive/send timeouts.
        self.timeout_ms = timeout_ms if timeout_ms > 0 else -1
        self._lock = threading.RLock()
        self._zmq = zmq.Context()
        self._socket = self._connect()

    def is_alive(self) -> bool:
        return self._process.is_alive()

    def cancel(self) -> None:
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def _connect(self):
        socket = self._zmq.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        socket.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        socket.connect(self.endpoint)
        return socket

    def execute_insert_batch(
        self,
        *,
        metadata: dict,
        jobs: list[dict],
        file_path: str,
        profile_path: str | None = None,
    ) -> list[int]:
        request = encode_request(
            "insert_batch",
            {
                "metadata": metadata,
                "jobs": jobs,
                "file_path": file_path,
                "profile_path": profile_path,
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise InsertWorkerError("insert worker timeout") from exc
            except Exception as exc:
                self.close()
                raise InsertWorkerError(
                    f"insert worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise InsertWorkerError(
                    str(payload.get("error") or "insert worker error")
                )
            rows = payload.get("rows")
            if not isinstance(rows, list):
                raise InsertWorkerError("insert worker returned invalid rows")
            return [int(item) for item in rows]

    def execute_partitioned_insert(
        self,
        *,
        metadata: dict,
        database: str,
        schema: str,
        table: str,
        staging_dir: str,
        operation_id: str,
        jobs: list[dict],
        profile_path: str | None = None,
    ) -> dict:
        request = encode_request(
            "partitioned_insert",
            {
                "metadata": metadata,
                "database": database,
                "schema": schema,
                "table": table,
                "staging_dir": staging_dir,
                "operation_id": operation_id,
                "jobs": jobs,
                "profile_path": profile_path,
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise InsertWorkerError("DML worker timeout") from exc
            except Exception as exc:
                self.close()
                raise InsertWorkerError(
                    f"DML worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise InsertWorkerError(
                    str(payload.get("error") or "DML worker error")
                )
            return payload

    def execute_dml_rewrite(
        self,
        *,
        metadata: dict,
        job: dict,
        profile_path: str | None = None,
    ) -> dict:
        request = encode_request(
            "dml_rewrite",
            {
                "metadata": metadata,
                "job": job,
                "profile_path": profile_path,
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise InsertWorkerError("DML worker timeout") from exc
            except Exception as exc:
                self.close()
                raise InsertWorkerError(
                    f"DML worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise InsertWorkerError(
                    str(payload.get("error") or "DML worker error")
                )
            return payload

    def execute_partitioned_dml(
        self,
        *,
        metadata: dict,
        job: dict,
        candidate_names: list[str],
        profile_path: str | None = None,
    ) -> dict:
        request = encode_request(
            "partitioned_rewrite",
            {
                "metadata": metadata,
                "job": job,
                "candidate_names": candidate_names,
                "profile_path": profile_path,
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise InsertWorkerError("DML worker timeout") from exc
            except Exception as exc:
                self.close()
                raise InsertWorkerError(
                    f"DML worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise InsertWorkerError(
                    str(payload.get("error") or "DML worker error")
                )
            return payload

    def execute_reorder(
        self,
        *,
        metadata: dict,
        job: dict,
    ) -> dict:
        request = encode_request(
            "reorder",
            {
                "metadata": metadata,
                "job": job,
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise InsertWorkerError("DML worker timeout") from exc
            except Exception as exc:
                self.close()
                raise InsertWorkerError(
                    f"DML worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise InsertWorkerError(
                    str(payload.get("error") or "DML worker error")
                )
            return payload

    def execute_partitioned_reorder(
        self,
        *,
        metadata: dict,
        job: dict,
        candidate_names: list[str],
    ) -> dict:
        request = encode_request(
            "partitioned_reorder",
            {
                "metadata": metadata,
                "job": job,
                "candidate_names": candidate_names,
            },
        )
        with self._lock:
            try:
                self._socket.send(json.dumps(request).encode("utf-8"))
                payload = json.loads(self._socket.recv().decode("utf-8"))
            except zmq.Again as exc:
                self.close()
                raise InsertWorkerError("DML worker timeout") from exc
            except Exception as exc:
                self.close()
                raise InsertWorkerError(
                    f"DML worker request failed: {exc}"
                ) from exc
            if not payload.get("ok"):
                raise InsertWorkerError(
                    str(payload.get("error") or "DML worker error")
                )
            return payload

    def close(self) -> None:
        try:
            with self._lock:
                self._socket.setsockopt(zmq.RCVTIMEO, 5000)
                self._socket.setsockopt(zmq.SNDTIMEO, 5000)
                self._socket.send(
                    json.dumps(
                        encode_request("stop", {})
                    ).encode("utf-8")
                )
                self._socket.recv()
        except Exception:
            pass
        try:
            self._socket.close(linger=0)
        except Exception:
            pass
        try:
            self._zmq.term()
        except Exception:
            pass
        self._process.join(timeout=5)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        if getattr(self, "_job", None) is not None:
            self._job.close()
            self._job = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
