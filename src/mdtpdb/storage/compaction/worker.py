# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Parquet compaction: background and on demand.

When users load data in small blocks, the table folder accumulates many small
files: that is bad both for reads (many file opens) and for metadata. The
worker periodically finds such files and merges them into larger ones; the
same operation can be triggered manually (Flight action `compact`).

Read-side atomicity is provided by the `TableMetadata.files` manifest:

1. merged files are written next to the source files (`merged-*.parquet`);
2. the manifest is swapped atomically (old names -> new ones) and published;
3. old files are deleted only afterwards and with a `grace_seconds` delay
   (a query started on the old snapshot still has time to finish).

Partitioned tables compact each active partition independently. The
partition manifest is swapped with a CAS-style check, so concurrent DML or
ingest files are preserved; old files are removed after the grace period.

External tables without a manifest (registered from a ready dataset) are not
compacted: the whole folder is read for them, and swapping a file set would
not be atomic.
"""

import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import duckdb

from mdtpdb.catalog.metadata.model import DEFAULT_SCHEMA
from mdtpdb.runtime.config import CompactionConfig
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    duckdb_compression,
    normalize_parquet_compression,
)
from mdtpdb.sql.text import lookup_name, quote_string_literal
from mdtpdb.runtime.worker_limits import (
    configure_duckdb_connection,
    make_worker_temp_directory,
    remove_worker_temp_directory,
)
from mdtpdb.storage.files.store import fsync_directory, fsync_file
from mdtpdb.storage.files.s3 import is_s3_uri


class CompactionWorker(threading.Thread):
    """Background compaction thread plus manual trigger."""

    def __init__(
        self,
        catalog,
        snapshot,
        config: CompactionConfig,
        dml_pending=None,
        merge_worker=None,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        temp_root: str | None = None,
    ) -> None:
        super().__init__(name="mdtpdb-compaction", daemon=True)

        self.catalog = catalog
        self.snapshot = snapshot
        self.config = config
        self._temp_path = make_worker_temp_directory(
            temp_root,
            "compaction-planner",
        )
        self.temp_directory = (
            str(self._temp_path) if self._temp_path is not None else None
        )
        self.parquet_compression = normalize_parquet_compression(
            parquet_compression
        )
        self._dml_pending = dml_pending
        self.merge_worker = merge_worker

        self._stop = threading.Event()
        self._run_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self.stats = {
            "runs": 0,
            "tables_compacted": 0,
            "files_removed": 0,
            "files_added": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "last_run": None,
            "last_error": None,
            "deferred_runs": 0,
            "last_defer_reason": None,
        }
        self._state = "starting" if config.enabled else "disabled"
        self._current = {}
        self._last_started_at = None
        self._last_finished_at = None
        self._last_status = None
        self._runs = deque(maxlen=50)
        self._errors = deque(maxlen=100)
        self._table_results = {}

    # --- lifecycle --------------------------------------------------------

    def run(self) -> None:
        log.info(
            "compaction: worker started (interval=%ss, min_files=%s, "
            "small<%sMB, target=%sMB)",
            self.config.interval_seconds,
            self.config.min_files,
            self.config.min_file_size_mb,
            self.config.target_file_size_mb,
        )
        with self._stats_lock:
            self._state = "running"

        while not self._stop.wait(self.config.interval_seconds):
            try:
                self.run_once()
            except Exception:
                log.exception("compaction: run failed")

        with self._stats_lock:
            self._state = "stopped"
        log.info("compaction: worker stopped")

    def stop(self) -> None:
        self._stop.set()

    def cleanup(self) -> None:
        remove_worker_temp_directory(self._temp_path)
        self._temp_path = None

    def _prune_expired_partitions(self) -> None:
        prune = getattr(self.catalog, "prune_expired_partitions", None)
        if prune is None:
            return
        try:
            prune()
        except Exception:
            log.warning("compaction: partition retention failed", exc_info=True)

    def _deadline(self) -> float | None:
        seconds = int(self.config.max_run_seconds or 0)
        if seconds <= 0:
            return None
        return time.monotonic() + seconds

    def _timed_out(self, deadline: float | None) -> bool:
        return deadline is not None and time.monotonic() >= deadline

    def _dml_deferred(self) -> bool:
        """Return True when permanent DML should take priority."""
        if not self.config.defer_if_dml_pending or self._dml_pending is None:
            return False
        try:
            return bool(self._dml_pending())
        except Exception as exc:
            log.warning("compaction: DML queue probe failed: %s", exc)
            return False

    def stats_snapshot(self) -> dict:
        with self._stats_lock:
            return dict(self.stats)

    def status_snapshot(self) -> dict:
        with self._stats_lock:
            return {
                **self.stats,
                "state": self._state,
                "current": dict(self._current),
                "last_started_at": self._last_started_at,
                "last_finished_at": self._last_finished_at,
                "last_status": self._last_status,
                "config": {
                    "enabled": self.config.enabled,
                    "interval_seconds": self.config.interval_seconds,
                    "min_file_size_bytes": self.config.min_file_size_bytes,
                    "min_files": self.config.min_files,
                    "target_file_size_bytes": self.config.target_file_size_bytes,
                    "grace_seconds": self.config.grace_seconds,
                    "max_run_seconds": self.config.max_run_seconds,
                    "max_batch_seconds": self.config.max_batch_seconds,
                    "defer_if_dml_pending": self.config.defer_if_dml_pending,
                },
            }

    def runs_snapshot(self) -> list[dict]:
        with self._stats_lock:
            return list(self._runs)

    def errors_snapshot(self) -> list[dict]:
        with self._stats_lock:
            return list(self._errors)

    def table_results_snapshot(self) -> dict:
        with self._stats_lock:
            return dict(self._table_results)

    def _record_error(self, run_id, database, schema, table, phase, exc):
        with self._stats_lock:
            self._errors.append(
                {
                    "occurred_at": datetime.now(timezone.utc),
                    "run_id": run_id,
                    "database_name": database,
                    "schema_name": schema,
                    "table_name": table,
                    "phase": phase,
                    "error": str(exc),
                    "error_class": type(exc).__name__,
                    "retryable": True,
                }
            )
            self.stats["last_error"] = str(exc)

    def _record_run(self, run_id, trigger, force, started_at, finished_at,
                    status, scanned, compacted, skipped, errors,
                    files_before, files_after, bytes_before, bytes_after,
                    merge_seconds=0.0, commit_seconds=0.0):
        duration = max(0.0, finished_at - started_at)
        scan_seconds = max(0.0, duration - merge_seconds - commit_seconds)
        with self._stats_lock:
            self._runs.append(
                {
                    "run_id": run_id,
                    "trigger": trigger,
                    "force": bool(force),
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_seconds": duration,
                    "scan_ms": round(scan_seconds * 1000.0, 3),
                    "merge_ms": round(max(0.0, merge_seconds) * 1000.0, 3),
                    "commit_ms": round(max(0.0, commit_seconds) * 1000.0, 3),
                    "status": status,
                    "tables_scanned": scanned,
                    "tables_compacted": compacted,
                    "tables_skipped": skipped,
                    "files_before": files_before,
                    "files_after": files_after,
                    "bytes_before": bytes_before,
                    "bytes_after": bytes_after,
                    "error_count": errors,
                }
            )

    # --- one pass over all tables -----------------------------------------

    def run_once(self) -> dict:
        run_id = uuid4().hex[:12]
        started_at = time.time()
        scanned = compacted = skipped = errors = 0
        files_before = files_after = bytes_before = bytes_after = 0
        merge_seconds = commit_seconds = 0.0

        deadline = self._deadline()
        stopped_early = False
        deferred = False

        with self._stats_lock:
            self._state = "running"
            self._last_started_at = started_at
            self._current = {"run_id": run_id, "phase": "scan"}

        with self._run_lock:
            self._prune_expired_partitions()
            metadata = self.snapshot()
            if metadata is None:
                with self._stats_lock:
                    self._current = {}
                    self._state = "running"
                return self.stats_snapshot()

            connection = duckdb.connect(":memory:")
            configure_duckdb_connection(
                connection,
                temp_directory=self.temp_directory,
            )

            try:
                for database in list(metadata.databases.values()):
                    for schema in list(database.schemas.values()):
                        for table in list(schema.tables.values()):
                            if self._stop.is_set() or self._timed_out(deadline):
                                stopped_early = True
                                break
                            if self._dml_deferred():
                                deferred = True
                                break
                            if not table.files and not table.partition_strategy:
                                continue
                            scanned += 1
                            with self._stats_lock:
                                self._current = {
                                    "run_id": run_id,
                                    "database": database.name,
                                    "schema": schema.name,
                                    "table": table.name,
                                    "phase": "scan",
                                    "started_at": started_at,
                                }
                            try:
                                outcome = self._compact_table(
                                    database,
                                    schema,
                                    table,
                                    connection,
                                    deadline=deadline,
                                    respect_dml=True,
                                )
                                if outcome.get("timeout"):
                                    stopped_early = True
                                if outcome.get("deferred"):
                                    deferred = True
                                merge_seconds += float(
                                    outcome.get("merge_seconds") or 0.0
                                )
                                commit_seconds += float(
                                    outcome.get("commit_seconds") or 0.0
                                )
                                if outcome.get("compacted"):
                                    compacted += 1
                                    files_before += outcome.get("merged_from", 0)
                                    files_after += outcome.get("merged_to", 0)
                                    bytes_before += outcome.get("bytes_before", 0)
                                    bytes_after += outcome.get("bytes_after", 0)
                                else:
                                    skipped += 1
                            except Exception as exc:
                                errors += 1
                                self._record_error(
                                    run_id, database.name, schema.name, table.name,
                                    "compact", exc,
                                )
                                log.exception(
                                    "compaction: failed for %s.%s.%s",
                                    database.name, schema.name, table.name,
                                )
                            if stopped_early or deferred:
                                break
                        if stopped_early or deferred:
                            break
                    if stopped_early or deferred:
                        break
            finally:
                connection.close()

            finished_at = time.time()
            if deferred:
                status = "deferred"
            elif stopped_early:
                status = "timeout"
            else:
                status = "partial" if errors else "ok"
            self._record_run(
                run_id, "background", False, started_at, finished_at, status,
                scanned, compacted, skipped, errors,
                files_before, files_after, bytes_before, bytes_after,
                merge_seconds=merge_seconds,
                commit_seconds=commit_seconds,
            )
            with self._stats_lock:
                self.stats["runs"] += 1
                self.stats["last_run"] = finished_at
                self.stats["bytes_before"] += bytes_before
                self.stats["bytes_after"] += bytes_after
                self._last_finished_at = finished_at
                self._last_status = status
                if deferred:
                    self.stats["deferred_runs"] += 1
                    self.stats["last_defer_reason"] = (
                        "permanent DML queue is not empty"
                    )
                self._current = {}

        return self.stats_snapshot()

    # --- manual trigger ---------------------------------------------------

    def compact(
        self,
        database: str | None = None,
        schema: str | None = None,
        table: str | None = None,
        force: bool = True,
    ) -> dict:
        """
        Compact one table or the whole database.

        `force=True` (the default for a manual run) ignores the `min_files`
        threshold: two small files are enough.
        """
        run_id = uuid4().hex[:12]
        started_at = time.time()
        deadline = self._deadline()
        stopped_early = False
        scanned = compacted_count = skipped = errors = 0
        files_before = files_after = bytes_before = bytes_after = 0
        merge_seconds = commit_seconds = 0.0

        with self._run_lock:
            metadata = self.snapshot()
            if metadata is None:
                raise ValueError("catalog is not ready")

            db = self._resolve_database(metadata, database)

            if table:
                schema_obj = lookup_name(db.schemas, schema or DEFAULT_SCHEMA)
                if schema_obj is None:
                    raise ValueError(
                        f"schema '{schema}' not found in database '{db.name}'"
                    )

                table_obj = lookup_name(schema_obj.tables, table)
                if table_obj is None:
                    raise ValueError(
                        f"table '{table}' not found in {db.name}.{schema_obj.name}"
                    )

                targets = [(db, schema_obj, table_obj)]
            else:
                targets = [
                    (db, schema_obj, table_obj)
                    for schema_obj in db.schemas.values()
                    for table_obj in schema_obj.tables.values()
                ]

            connection = duckdb.connect(":memory:")
            configure_duckdb_connection(
                connection,
                temp_directory=self.temp_directory,
            )
            results = []

            try:
                for db_obj, schema_obj, table_obj in targets:
                    if self._stop.is_set() or self._timed_out(deadline):
                        stopped_early = True
                        break
                    if not table_obj.files and not table_obj.partition_strategy:
                        continue

                    scanned += 1
                    try:
                        outcome = self._compact_table(
                            db_obj,
                            schema_obj,
                            table_obj,
                            connection,
                            force=force,
                            deadline=deadline,
                        )
                        results.append(outcome)
                        if outcome.get("timeout"):
                            stopped_early = True
                        merge_seconds += float(
                            outcome.get("merge_seconds") or 0.0
                        )
                        commit_seconds += float(
                            outcome.get("commit_seconds") or 0.0
                        )
                        if outcome.get("compacted"):
                            compacted_count += 1
                            files_before += outcome.get("merged_from", 0)
                            files_after += outcome.get("merged_to", 0)
                            bytes_before += outcome.get("bytes_before", 0)
                            bytes_after += outcome.get("bytes_after", 0)
                        else:
                            skipped += 1
                    except Exception as exc:
                        errors += 1
                        self._record_error(
                            run_id, db_obj.name, schema_obj.name,
                            table_obj.name, "compact", exc,
                        )
                        log.exception(
                            "compaction: manual run failed for %s.%s.%s",
                            db_obj.name, schema_obj.name, table_obj.name,
                        )
                        results.append(
                            {
                                "database": db_obj.name,
                                "schema": schema_obj.name,
                                "table": table_obj.name,
                                "compacted": False,
                                "error": str(exc),
                            }
                        )
                    if stopped_early:
                        break
            finally:
                connection.close()

        compacted = [item for item in results if item.get("compacted")]
        finished_at = time.time()
        status = "timeout" if stopped_early else ("partial" if errors else "ok")
        self._record_run(
            run_id, "manual", force, started_at, finished_at,
            status, scanned, compacted_count, skipped,
            errors, files_before, files_after, bytes_before, bytes_after,
            merge_seconds=merge_seconds,
            commit_seconds=commit_seconds,
        )
        with self._stats_lock:
            self.stats["runs"] += 1
            self.stats["last_run"] = finished_at
            self._last_finished_at = finished_at
            self._last_status = status

        return {
            "database": db.name,
            "compacted": len(compacted),
            "tables": results,
            "timeout": stopped_early,
        }

    @staticmethod
    def _resolve_database(metadata, name: str | None):
        if name:
            database = lookup_name(metadata.databases, name)
            if database is None:
                raise ValueError(f"database '{name}' not found")
            return database

        if len(metadata.databases) == 1:
            return next(iter(metadata.databases.values()))

        if not metadata.databases:
            raise ValueError("no databases registered")

        raise ValueError(
            "database is required when several databases exist: "
            + ", ".join(sorted(metadata.databases))
        )

    # --- details ----------------------------------------------------------

    def _compact_partitioned_table(
        self,
        database,
        schema,
        table,
        connection,
        force: bool = False,
        deadline: float | None = None,
        respect_dml: bool = False,
    ) -> dict:
        """Compact every active partition of a partitioned table."""
        outcome = {
            "database": database.name,
            "schema": schema.name,
            "table": table.name,
            "compacted": False,
            "files": 0,
            "merged_from": 0,
            "merged_to": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "timeout": False,
            "deferred": False,
            "merge_seconds": 0.0,
            "commit_seconds": 0.0,
            "partitions": [],
        }
        if is_s3_uri(table.location):
            return outcome

        base = Path(
            table.location
            or f"{database.location}/{schema.name}/{table.name}"
        )
        if not base.is_dir():
            return outcome

        for partition in list(table.partitions):
            if getattr(partition, "state", "active") != "active":
                continue
            if self._stop.is_set() or self._timed_out(deadline):
                outcome["timeout"] = True
                break
            if respect_dml and self._dml_deferred():
                outcome["deferred"] = True
                break
            if not partition.files:
                continue
            try:
                with self.catalog.partition_lease(
                    database.name,
                    schema.name,
                    table.name,
                    partition.name,
                    owner=f"compaction:{id(self)}",
                ):
                    partition_outcome = self._compact_partition(
                        database,
                        schema,
                        table,
                        partition,
                        connection,
                        force=force,
                        deadline=deadline,
                        respect_dml=respect_dml,
                    )
            except Exception as exc:
                log.info(
                    "compaction: skipped leased/unavailable partition %s.%s.%s/%s: %s",
                    database.name,
                    schema.name,
                    table.name,
                    partition.name,
                    exc,
                )
                continue
            outcome["partitions"].append(partition_outcome)
            outcome["files"] += partition_outcome.get("files", 0)
            outcome["merge_seconds"] += float(
                partition_outcome.get("merge_seconds") or 0.0
            )
            outcome["commit_seconds"] += float(
                partition_outcome.get("commit_seconds") or 0.0
            )
            if partition_outcome.get("compacted"):
                outcome["compacted"] = True
                outcome["merged_from"] += partition_outcome.get("merged_from", 0)
                outcome["merged_to"] += partition_outcome.get("merged_to", 0)
                outcome["bytes_before"] += partition_outcome.get("bytes_before", 0)
                outcome["bytes_after"] += partition_outcome.get("bytes_after", 0)
            if partition_outcome.get("timeout"):
                outcome["timeout"] = True
            if partition_outcome.get("deferred"):
                outcome["deferred"] = True
            if outcome["timeout"] or outcome["deferred"]:
                break

        if outcome["compacted"]:
            with self._stats_lock:
                self.stats["files_removed"] += outcome["merged_from"]
                self.stats["files_added"] += outcome["merged_to"]
                self.stats["tables_compacted"] += 1
                self._table_results[
                    (database.name, schema.name, table.name)
                ] = {
                    **outcome,
                    "last_attempt_at": time.time(),
                    "last_status": "ok",
                }
            log.info(
                "compaction: %s.%s.%s partitioned table merged %d file(s) "
                "into %d across %d partition(s)",
                database.name,
                schema.name,
                table.name,
                outcome["merged_from"],
                outcome["merged_to"],
                sum(
                    1
                    for item in outcome["partitions"]
                    if item.get("compacted")
                ),
            )
        return outcome

    def _compact_partition(
        self,
        database,
        schema,
        table,
        partition,
        connection,
        force: bool = False,
        deadline: float | None = None,
        respect_dml: bool = False,
    ) -> dict:
        outcome = {
            "database": database.name,
            "schema": schema.name,
            "table": table.name,
            "partition": partition.name,
            "compacted": False,
            "files": len(partition.files),
            "merged_from": 0,
            "merged_to": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "timeout": False,
            "deferred": False,
            "merge_seconds": 0.0,
            "commit_seconds": 0.0,
        }
        base = Path(
            table.location
            or f"{database.location}/{schema.name}/{table.name}"
        )
        folder = base / (
            partition.directory or f"partitions/{partition.name}"
        )
        if not folder.is_dir():
            return outcome

        files = [
            name for name in partition.files if (folder / name).is_file()
        ]
        outcome["files"] = len(files)
        if not files:
            return outcome

        sizes = {name: (folder / name).stat().st_size for name in files}
        self._gc(folder, set(partition.files))

        if force:
            candidates = [
                name
                for name in files
                if sizes[name] < self.config.target_file_size_bytes
            ]
            minimum = 2
        else:
            candidates = [
                name
                for name in files
                if sizes[name] < self.config.min_file_size_bytes
            ]
            minimum = self.config.min_files

        if len(candidates) < minimum:
            return outcome

        batches = self._batches(candidates, sizes)
        merge_started = time.perf_counter()
        merged_from, merged_to = self._merge_batches(
            database,
            schema,
            table,
            folder,
            connection,
            batches,
            sizes,
            outcome,
            respect_dml=respect_dml,
            deadline=deadline,
            partition=partition,
        )
        outcome["merge_seconds"] = outcome.get("merge_seconds", 0.0) + (
            time.perf_counter() - merge_started
        )

        if not merged_to:
            return outcome

        commit_started = time.perf_counter()
        applied = self.catalog.apply_partition_compaction(
            database.name,
            schema.name,
            table.name,
            partition.name,
            merged_from,
            merged_to,
        )
        outcome["commit_seconds"] = outcome.get("commit_seconds", 0.0) + (
            time.perf_counter() - commit_started
        )
        if not applied:
            for name in merged_to:
                (folder / name).unlink(missing_ok=True)
            log.info(
                "compaction: %s.%s.%s/%s changed during merge, skipped",
                database.name,
                schema.name,
                table.name,
                partition.name,
            )
            return outcome

        referenced = set(merged_to) | {
            name for name in partition.files if name not in set(merged_from)
        }
        removed = self._gc(folder, referenced)
        outcome.update(
            compacted=True,
            merged_from=len(merged_from),
            merged_to=len(merged_to),
            bytes_before=sum(sizes[name] for name in merged_from),
            bytes_after=sum(
                (folder / name).stat().st_size for name in merged_to
            ),
        )
        log.info(
            "compaction: %s.%s.%s/%s merged %d file(s) into %d, removed %d old",
            database.name,
            schema.name,
            table.name,
            partition.name,
            len(merged_from),
            len(merged_to),
            removed,
        )
        return outcome

    def _merge_batches(
        self,
        database,
        schema,
        table,
        folder: Path,
        connection,
        batches: list[list[str]],
        sizes: dict[str, int],
        outcome: dict,
        *,
        respect_dml: bool,
        deadline: float | None,
        partition=None,
    ) -> tuple[list[str], list[str]]:
        """Merge selected batches; return (merged_from, merged_to)."""
        if self.merge_worker is not None:
            return self._merge_batches_remote(
                database,
                schema,
                table,
                folder,
                batches,
                sizes,
                outcome,
                respect_dml=respect_dml,
                deadline=deadline,
                partition=partition,
            )
        merged_from: list[str] = []
        merged_to: list[str] = []
        label = f"{database.name}.{schema.name}.{table.name}"
        if partition is not None:
            label += f"/{partition.name}"

        for batch in batches:
            if len(batch) < 2:
                continue
            if respect_dml and self._dml_deferred():
                outcome["deferred"] = True
                break
            if self._stop.is_set() or self._timed_out(deadline):
                outcome["timeout"] = True
                break

            out_name = f"merged-{uuid4().hex[:12]}.parquet"
            out_path = folder / out_name
            interrupted = threading.Event()
            timer = None

            def interrupt_merge() -> None:
                interrupted.set()
                try:
                    connection.interrupt()
                except Exception:
                    pass

            if self.config.max_batch_seconds > 0:
                timer = threading.Timer(
                    self.config.max_batch_seconds, interrupt_merge
                )
                timer.daemon = True
                timer.start()
            try:
                connection.execute(
                    "COPY (SELECT * FROM read_parquet([{}])) "
                    "TO {} (FORMAT parquet, COMPRESSION {})".format(
                        ", ".join(
                            quote_string_literal(str(folder / name)) for name in batch
                        ),
                        quote_string_literal(str(out_path)),
                        duckdb_compression(self.parquet_compression),
                    )
                )
                fsync_file(out_path)
                fsync_directory(folder)
            except Exception as exc:
                out_path.unlink(missing_ok=True)
                if interrupted.is_set():
                    outcome["timeout"] = True
                    if partition is not None:
                        log.info(
                            "compaction: partition merge timed out for %s",
                            label,
                        )
                    else:
                        log.info("compaction: merge timed out for %s", label)
                    break
                if partition is not None:
                    log.warning(
                        "compaction: partition merge failed for %s: %s",
                        folder,
                        exc,
                    )
                else:
                    log.warning("compaction: merge failed for %s: %s", folder, exc)
                with self._stats_lock:
                    current_run = self._current.get("run_id", "current")
                self._record_error(
                    current_run,
                    database.name,
                    schema.name,
                    table.name,
                    "merge",
                    exc,
                )
                continue
            finally:
                if timer is not None:
                    timer.cancel()

            merged_from.extend(batch)
            merged_to.append(out_name)
            if self._timed_out(deadline):
                outcome["timeout"] = True
                break

        if respect_dml and self._dml_deferred():
            outcome["deferred"] = True
        return merged_from, merged_to

    def _merge_batches_remote(
        self,
        database,
        schema,
        table,
        folder: Path,
        batches: list[list[str]],
        sizes: dict[str, int],
        outcome: dict,
        *,
        respect_dml: bool,
        deadline: float | None,
        partition=None,
    ) -> tuple[list[str], list[str]]:
        """Merge via the maintenance worker; parent still owns all commits."""
        merged_from: list[str] = []
        merged_to: list[str] = []
        label = f"{database.name}.{schema.name}.{table.name}"
        if partition is not None:
            label += f"/{partition.name}"

        for batch in batches:
            if len(batch) < 2:
                continue
            if respect_dml and self._dml_deferred():
                outcome["deferred"] = True
                break
            if self._stop.is_set() or self._timed_out(deadline):
                outcome["timeout"] = True
                break
            try:
                result = self.merge_worker.merge_batch(
                    folder=str(folder),
                    files=list(batch),
                    max_batch_seconds=self.config.max_batch_seconds,
                )
            except Exception as exc:
                with self._stats_lock:
                    current_run = self._current.get("run_id", "current")
                self._record_error(
                    current_run,
                    database.name,
                    schema.name,
                    table.name,
                    "merge",
                    exc,
                )
                if partition is not None:
                    log.warning(
                        "compaction: partition merge failed for %s: %s",
                        folder,
                        exc,
                    )
                else:
                    log.warning("compaction: merge failed for %s: %s", folder, exc)
                continue

            if result.get("timeout"):
                outcome["timeout"] = True
                if partition is not None:
                    log.info(
                        "compaction: partition merge timed out for %s",
                        label,
                    )
                else:
                    log.info("compaction: merge timed out for %s", label)
                break
            if not result.get("merged"):
                continue
            merged_from.extend(batch)
            merged_to.append(str(result["name"]))
            if self._timed_out(deadline):
                outcome["timeout"] = True
                break

        if respect_dml and self._dml_deferred():
            outcome["deferred"] = True
        return merged_from, merged_to

    def _compact_table(
        self,
        database,
        schema,
        table,
        connection,
        force: bool = False,
        deadline: float | None = None,
        respect_dml: bool = False,
    ) -> dict:
        if table.partition_strategy:
            return self._compact_partitioned_table(
                database,
                schema,
                table,
                connection,
                force=force,
                deadline=deadline,
                respect_dml=respect_dml,
            )
        outcome = {
            "database": database.name,
            "schema": schema.name,
            "table": table.name,
            "compacted": False,
            "files": len(table.files),
            "merged_from": 0,
            "merged_to": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "timeout": False,
            "deferred": False,
            "merge_seconds": 0.0,
            "commit_seconds": 0.0,
        }

        if is_s3_uri(table.location):
            # External S3 tables are read-only and are not compacted here.
            return outcome

        folder = Path(
            table.location
            or f"{database.location}/{schema.name}/{table.name}"
        )

        if not folder.is_dir():
            return outcome

        files = [
            name for name in table.files if (folder / name).is_file()
        ]
        outcome["files"] = len(files)

        if not files:
            return outcome

        sizes = {name: (folder / name).stat().st_size for name in files}

        # Clean up files dropped from the manifest by earlier merges
        # (respecting grace: a query on the old snapshot can still finish).
        self._gc(folder, set(table.files))

        if force:
            candidates = [
                name
                for name in files
                if sizes[name] < self.config.target_file_size_bytes
            ]
            minimum = 2
        else:
            candidates = [
                name
                for name in files
                if sizes[name] < self.config.min_file_size_bytes
            ]
            minimum = self.config.min_files

        if len(candidates) < minimum:
            return outcome

        batches = self._batches(candidates, sizes)
        merge_started = time.perf_counter()
        merged_from, merged_to = self._merge_batches(
            database,
            schema,
            table,
            folder,
            connection,
            batches,
            sizes,
            outcome,
            respect_dml=respect_dml,
            deadline=deadline,
        )
        outcome["merge_seconds"] = outcome.get("merge_seconds", 0.0) + (
            time.perf_counter() - merge_started
        )

        if not merged_to:
            return outcome

        commit_started = time.perf_counter()
        applied = self.catalog.apply_compaction(
            database.name,
            schema.name,
            table.name,
            merged_from,
            merged_to,
        )
        outcome["commit_seconds"] = outcome.get("commit_seconds", 0.0) + (
            time.perf_counter() - commit_started
        )

        if not applied:
            for name in merged_to:
                (folder / name).unlink(missing_ok=True)
            log.info(
                "compaction: %s.%s.%s changed during merge, skipped",
                database.name,
                schema.name,
                table.name,
            )
            return outcome

        referenced = set(merged_to) | {
            name for name in table.files if name not in set(merged_from)
        }
        removed = self._gc(folder, referenced)

        outcome.update(
            compacted=True,
            merged_from=len(merged_from),
            merged_to=len(merged_to),
            bytes_before=sum(sizes[name] for name in merged_from),
            bytes_after=sum(
                (folder / name).stat().st_size for name in merged_to
            ),
        )

        with self._stats_lock:
            self.stats["files_removed"] += len(merged_from)
            self.stats["files_added"] += len(merged_to)
            self.stats["tables_compacted"] += 1
            self._table_results[(database.name, schema.name, table.name)] = {
                **outcome,
                "last_attempt_at": time.time(),
                "last_status": "ok",
            }

        log.info(
            "compaction: %s.%s.%s merged %d file(s) into %d, removed %d old",
            database.name,
            schema.name,
            table.name,
            len(merged_from),
            len(merged_to),
            removed,
        )

        return outcome

    def _batches(self, small: list[str], sizes: dict[str, int]) -> list[list[str]]:
        """Group small files so the result is approximately target size."""
        target = self.config.target_file_size_bytes

        batches: list[list[str]] = []
        current: list[str] = []
        total = 0

        for name in sorted(small, key=lambda item: sizes[item], reverse=True):
            size = sizes[name]

            if current and total + size > target:
                batches.append(current)
                current = []
                total = 0

            current.append(name)
            total += size

        if current:
            batches.append(current)

        return batches

    def _can_delete_data(self) -> bool:
        checker = getattr(self.catalog, "can_delete_data", None)
        if checker is None:
            return True
        try:
            return bool(checker())
        except Exception:
            log.warning(
                "compaction: cannot verify reader leases; skipping GC",
                exc_info=True,
            )
            return False

    def _gc(self, folder: Path, referenced: set[str]) -> int:
        """Delete files not in the manifest that are older than grace."""
        if not self._can_delete_data():
            log.info(
                "compaction: active readers; retaining unreferenced files in %s",
                folder,
            )
            return 0
        removed = 0
        deadline = time.time() - self.config.grace_seconds

        for path in folder.glob("*.parquet"):
            if path.name in referenced:
                continue

            try:
                if path.stat().st_mtime > deadline:
                    continue
                path.unlink()
                removed += 1
            except OSError as exc:
                log.warning("compaction: cannot remove %s: %s", path, exc)

        return removed
