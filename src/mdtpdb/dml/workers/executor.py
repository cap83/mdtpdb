# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Permanent-DML coordination in the coordinator process.

The write scheduler owns the durable queue/WAL and invokes this executor;
all DuckDB and parquet work is delegated to DML workers through the worker
pool. The coordinator never opens DuckDB or writes parquet for DML.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable
from uuid import uuid4

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.catalog.operations.service import CatalogError
from mdtpdb.dml.lookup import find_dml_table
from mdtpdb.dml.reorder import ReorderExecutor
from mdtpdb.dml.scheduler.queue import DmlJob
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.query_profile import query_hash
from mdtpdb.runtime.proc_stats import process_stats
from mdtpdb.runtime.duckdb_profile import (
    flatten_plan_nodes,
    profile_resource_fields,
    read_duckdb_profile,
    resource_deltas,
)
from mdtpdb.runtime.trace import start_trace, trace_stage
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    SessionContext,
    TableResolver,
)


class DmlExecutor:
    """Execute one permanent-DML job or a consecutive INSERT batch."""

    def __init__(
        self,
        metadata_getter: Callable[[], Metadata],
        catalog,
        insert_worker=None,
        file_prefilter: bool = False,
        profile_sink=None,
    ) -> None:
        self._metadata_getter = metadata_getter
        self.catalog = catalog
        self.insert_worker = insert_worker
        self.file_prefilter = bool(file_prefilter)
        self._profile_sink = profile_sink
        self.reorder = ReorderExecutor(
            metadata_getter,
            catalog,
            insert_worker,
            can_delete_data=self._can_delete_data,
            folder_resolver=self._dml_folder,
        )

    @property
    def metadata(self) -> Metadata:
        return self._metadata_getter()

    def _dml_table(self, parts: list[str]):
        return find_dml_table(self.metadata, parts)

    def cancel(self, operation_id: str) -> bool:
        """Request cancellation of a currently executing DML worker operation."""
        cancel = getattr(self.insert_worker, "cancel", None)
        if cancel is None:
            return False
        return bool(cancel(str(operation_id)))

    def _new_worker_profile_path(self, trace) -> str | None:
        if trace is None:
            return None
        handle, path = tempfile.mkstemp(
            prefix="mdtpdb-dml-profile-",
            suffix=".json",
        )
        os.close(handle)
        return path

    def _consume_worker_profile(self, trace, path: str | None) -> None:
        if not path:
            return
        try:
            if trace is not None:
                data = read_duckdb_profile(path)
                fields = profile_resource_fields(data)
                if fields:
                    trace.update(**fields)
                plan_nodes = flatten_plan_nodes(data)
                if plan_nodes:
                    trace.update(plan_nodes=plan_nodes)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _try_remote_insert(
        self,
        spec,
        jobs: list[DmlJob],
        table,
        *,
        user: str | None,
        operation_id: str,
        trace=None,
    ) -> list[int] | None:
        """Run INSERT work in the dedicated worker when it is applicable."""
        if self.insert_worker is None or table.partition_strategy:
            return None
        with trace_stage(trace, "prepare"):
            prepared = self.catalog.prepare_ingest(
                spec.parts,
                column_count=len(table.columns),
                database_hint=spec.database,
                user=user,
                mode="append",
                operation_id=operation_id,
            )
        if prepared.get("partitioned"):
            return None
        payload_jobs = [
            {
                "operation_id": job.operation_id,
                "sql": job.spec.sql,
                "user": job.user,
                "database": job.spec.database,
            }
            for job in jobs
        ]
        profile_path = self._new_worker_profile_path(trace)
        try:
            with trace_stage(trace, "worker"):
                rows = self.insert_worker.execute_insert_batch(
                    metadata=encode_metadata(self.metadata),
                    jobs=payload_jobs,
                    file_path=prepared["file_path"],
                    profile_path=profile_path,
                )
        finally:
            self._consume_worker_profile(trace, profile_path)
        with trace_stage(trace, "commit"):
            self.catalog.commit_ingest(
                prepared,
                rows=sum(rows),
                column_count=len(table.columns),
                user=user,
                mode="append",
                operation_id=operation_id,
            )
        return rows

    def _try_remote_partitioned_insert(
        self,
        spec,
        jobs: list[DmlJob],
        table,
        *,
        user: str | None,
        operation_id: str,
        trace=None,
    ) -> list[int] | None:
        if self.insert_worker is None or not table.partition_strategy:
            return None
        token = operation_id or uuid4().hex[:12]
        with trace_stage(trace, "prepare"):
            prepared = self.catalog.prepare_ingest(
                spec.parts,
                column_count=len(table.columns),
                database_hint=spec.database,
                user=user,
                mode="append",
                operation_id=token,
            )
        if not prepared.get("partitioned"):
            return None
        staging = Path(prepared["location"]) / ".ingest-staging" / token
        payload_jobs = [
            {
                "operation_id": job.operation_id,
                "sql": job.spec.sql,
                "user": job.user,
                "database": job.spec.database,
            }
            for job in jobs
        ]
        profile_path = self._new_worker_profile_path(trace)
        try:
            with trace_stage(trace, "worker"):
                result = self.insert_worker.execute_partitioned_insert(
                    metadata=encode_metadata(self.metadata),
                    database=prepared["database"],
                    schema=prepared["schema"],
                    table=prepared["table"],
                    staging_dir=str(staging),
                    operation_id=token,
                    jobs=payload_jobs,
                    profile_path=profile_path,
                )
            rows = [int(item) for item in result.get("rows") or []]
            groups = result.get("groups") or []
            if groups:
                with trace_stage(trace, "commit"):
                    self.catalog.commit_partitioned_ingest(
                        spec.parts,
                        groups,
                        column_count=len(table.columns),
                        database_hint=spec.database,
                        user=user,
                        mode="append",
                        operation_id=token,
                    )
            return rows
        finally:
            self._consume_worker_profile(trace, profile_path)
            shutil.rmtree(staging, ignore_errors=True)

    def _can_delete_data(self) -> bool:
        checker = getattr(self.catalog, "can_delete_data", None)
        if checker is None:
            return True
        try:
            return bool(checker())
        except Exception:
            log.warning(
                "dml: cannot verify reader leases; retaining old files",
                exc_info=True,
            )
            return False

    def _dml_folder(self, spec, table) -> Path | None:
        folder = table.location
        if not folder:
            database = self.metadata.databases.get(spec.database)
            if database is None:
                return None
            folder = str(Path(database.location) / spec.schema / spec.table)
        return Path(folder)

    def _try_remote_dml_rewrite(
        self,
        job: DmlJob,
        table,
        trace=None,
    ) -> int | None:
        """Run non-partitioned UPDATE/DELETE in the DML worker."""
        spec = job.spec
        if (
            self.insert_worker is None
            or table.partition_strategy
            or spec.kind not in ("update", "delete")
        ):
            return None
        if not table.files:
            return 0
        prefix = f"dml-{job.operation_id}-"
        if any(name.startswith(prefix) for name in table.files):
            return 0
        folder = self._dml_folder(spec, table)
        staging = (
            folder / ".dml-staging" / job.operation_id
            if folder is not None
            else None
        )
        profile_path = self._new_worker_profile_path(trace)
        try:
            with trace_stage(trace, "worker"):
                result = self.insert_worker.execute_dml_rewrite(
                    metadata=encode_metadata(self.metadata),
                    job={
                        "operation_id": job.operation_id,
                        "sql": spec.sql,
                        "user": job.user,
                        "database": spec.database,
                        "file_prefilter": self.file_prefilter,
                    },
                    profile_path=profile_path,
                )
            if result.get("already_applied"):
                return 0
            staged = {
                str(item["name"]): Path(str(item["path"]))
                for item in result.get("staged", [])
            }
            if result.get("staging"):
                staging = Path(str(result["staging"]))
            rows = int(result.get("rows") or 0)
            with trace_stage(trace, "commit"):
                self.catalog.replace_table_files(
                    spec.parts,
                    list(table.files),
                    list(result.get("new_files") or []),
                    staged,
                    database_hint=spec.database,
                    user=job.user,
                    privilege=spec.kind.upper(),
                )
            return rows
        finally:
            self._consume_worker_profile(trace, profile_path)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def _try_remote_partitioned_dml(
        self,
        job: DmlJob,
        table,
        trace=None,
    ) -> int | None:
        """Run partitioned UPDATE/DELETE in the DML worker."""
        spec = job.spec
        if (
            self.insert_worker is None
            or not table.partition_strategy
            or spec.kind not in ("update", "delete")
        ):
            return None
        prefix = f"dml-{job.operation_id}-"
        if any(
            name.startswith(prefix)
            for partition in table.partitions
            for name in partition.files
        ):
            return 0
        candidates = self.partitioned_dml_candidates(job, table)
        candidate_names = [p.name for p in candidates if p.files]
        if not candidate_names:
            return 0

        folder_path = self._dml_folder(spec, table)
        if folder_path is None:
            return None

        lease_tokens: list[str] = []
        staging = folder_path / ".dml-staging" / job.operation_id
        profile_path = self._new_worker_profile_path(trace)
        try:
            for name in sorted(candidate_names):
                lease_tokens.append(
                    self.catalog.acquire_partition_lease(
                        spec.database,
                        spec.schema,
                        spec.table,
                        name,
                        owner=f"dml:{job.operation_id}",
                    )
                )
            with trace_stage(trace, "worker"):
                result = self.insert_worker.execute_partitioned_dml(
                    metadata=encode_metadata(self.metadata),
                    job={
                        "operation_id": job.operation_id,
                        "sql": spec.sql,
                        "user": job.user,
                        "database": spec.database,
                        "file_prefilter": self.file_prefilter,
                    },
                    candidate_names=sorted(candidate_names),
                    profile_path=profile_path,
                )
            if result.get("already_applied"):
                return 0
            raw_replacements = result.get("replacements") or []
            replacements: dict[str, dict] = {}
            for item in raw_replacements:
                staged = {
                    str(part["name"]): Path(str(part["path"]))
                    for part in item.get("staged_files") or []
                }
                replacements[str(item["partition"])] = {
                    "expected_files": list(item.get("expected_files") or []),
                    "new_files": list(item.get("new_files") or []),
                    "staged_files": staged,
                    "rows": int(item.get("rows") or 0),
                    "file_bytes": int(item.get("file_bytes") or 0),
                    "old_files": list(item.get("old_files") or []),
                }
            if result.get("staging"):
                staging = Path(str(result["staging"]))
            rows = int(result.get("rows") or 0)
            if replacements:
                with trace_stage(trace, "commit"):
                    self.catalog.replace_partition_files(
                        spec.parts,
                        replacements,
                        database_hint=spec.database,
                        user=job.user,
                        privilege=spec.kind.upper(),
                    )
                if self._can_delete_data():
                    for partition_name, item in replacements.items():
                        partition = next(
                            (
                                candidate
                                for candidate in table.partitions
                                if candidate.name == partition_name
                            ),
                            None,
                        )
                        if partition is None:
                            continue
                        partition_folder = folder_path / (
                            partition.directory
                            or f"partitions/{partition.name}"
                        )
                        for name in item.get("old_files", []):
                            if name in item.get("new_files", []):
                                continue
                            try:
                                (partition_folder / name).unlink(
                                    missing_ok=True
                                )
                            except OSError as exc:
                                log.warning(
                                    "pg: cannot remove old partition file %s: %s",
                                    partition_folder / name,
                                    exc,
                                )
                else:
                    log.info(
                        "dml: active readers retain old partition files for %s",
                        spec.table,
                    )
            return rows
        finally:
            self._consume_worker_profile(trace, profile_path)
            for token in lease_tokens:
                self.catalog.release_partition_lease(token)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def partitioned_dml_candidates(self, job, table):
        spec = job.spec
        resolver = TableResolver(
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            PermissionChecker(self.metadata, job.user),
            set(),
        )
        return resolver.selected_partitions_for_dml(table, spec.expression)

    def execute_insert_batch(self, jobs: list[DmlJob]) -> list[int]:
        """Write consecutive INSERT jobs into one parquet file."""
        if not jobs:
            return []
        spec = jobs[0].spec
        table = self._dml_table(spec.parts)
        if table is None:
            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )
        batch_id = jobs[0].operation_id
        expected_file = f"dml-{batch_id}.parquet"
        if expected_file in table.files:
            return [0] * len(jobs)

        profile_records: list[dict] = []
        batch_stats_start = (
            process_stats(os.getpid())
            if self._profile_sink is not None
            else None
        )
        trace = start_trace(
            "dml",
            protocol="dml",
            sql=spec.sql,
            profile_emit=(
                profile_records.append if self._profile_sink is not None else None
            ),
            profile_context={
                "session_id": "",
                "client_ip": "",
                "user_name": jobs[0].user or "",
                "database_name": spec.database,
                "schema_name": spec.schema,
                "operation_id": batch_id,
                "target": f"{spec.schema}.{spec.table}",
                "statement_class": "INSERT",
            },
            profile_sql=spec.sql,
            user=jobs[0].user,
            database=spec.database,
            schema=spec.schema,
        )
        if (
            trace is not None
            and getattr(jobs[0], "queue_wait_seconds", None) is not None
        ):
            trace.add(
                "queue_wait",
                max(0.0, float(jobs[0].queue_wait_seconds)),
            )
        try:
            if table.partition_strategy:
                remote_rows = self._try_remote_partitioned_insert(
                    spec,
                    jobs,
                    table,
                    user=jobs[0].user,
                    operation_id=batch_id,
                    trace=trace,
                )
            else:
                remote_rows = None
            if remote_rows is None:
                remote_rows = self._try_remote_insert(
                    spec,
                    jobs,
                    table,
                    user=jobs[0].user,
                    operation_id=batch_id,
                    trace=trace,
                )
            if remote_rows is None:
                raise CatalogError("DML worker pool is not configured")
        except Exception as exc:
            if trace is not None:
                code = getattr(exc, "code", None)
                canceled = code == "57014" or "cancel" in str(exc).lower()
                trace.finish(
                    status="canceled" if canceled else "error",
                    code=code,
                    error=str(exc),
                )
            if self._profile_sink is not None and profile_records:
                self._emit_batch_profiles(
                    jobs=jobs,
                    rows=[0] * len(jobs),
                    base=profile_records[0],
                )
            raise
        if trace is not None:
            resource_fields = resource_deltas(
                batch_stats_start,
                process_stats(os.getpid()),
            )
            resource_fields = {
                key: value
                for key, value in resource_fields.items()
                if trace.fields.get(key) is None
            }
            trace.finish(
                rows_affected=sum(int(value or 0) for value in remote_rows),
                **resource_fields,
            )
        if self._profile_sink is not None and profile_records:
            self._emit_batch_profiles(
                jobs=jobs,
                rows=remote_rows,
                base=profile_records[0],
            )
        return remote_rows

    def _emit_batch_profiles(self, *, jobs, rows, base) -> None:
        for job, value in zip(jobs, rows):
            record = dict(base)
            record["profile_id"] = "qp_" + uuid4().hex[:16]
            if (
                getattr(job, "queue_wait_seconds", None) is not None
                and isinstance(base.get("stages"), list)
            ):
                record["stages"] = [
                    {
                        **stage,
                        "duration_ms": (
                            round(
                                max(0.0, float(job.queue_wait_seconds))
                                * 1000.0,
                                3,
                            )
                            if stage.get("stage") == "queue_wait"
                            else stage.get("duration_ms")
                        ),
                    }
                    for stage in base["stages"]
                ]
            record["operation_id"] = job.operation_id
            record["target"] = f"{job.spec.schema}.{job.spec.table}"
            record["sql"] = job.spec.sql
            record["query_hash"] = query_hash(job.spec.sql)
            record["statement_class"] = job.spec.kind.upper()
            record["rows_affected"] = int(value or 0)
            try:
                self._profile_sink(record)
            except Exception:
                log.exception("dml: cannot emit batch profile")

    def execute_job(self, job: DmlJob) -> int:
        spec = job.spec
        trace = start_trace(
            "dml",
            protocol="dml",
            sql=spec.sql,
            profile_emit=self._profile_sink,
            profile_context={
                "session_id": "",
                "client_ip": "",
                "user_name": job.user or "",
                "database_name": spec.database,
                "schema_name": spec.schema,
                "operation_id": job.operation_id,
                "target": f"{spec.schema}.{spec.table}",
                "statement_class": spec.kind.upper(),
            },
            profile_sql=spec.sql,
            user=job.user,
            database=spec.database,
            schema=spec.schema,
        )
        dml_stats_start = (
            process_stats(os.getpid()) if trace is not None else None
        )
        if (
            trace is not None
            and getattr(job, "queue_wait_seconds", None) is not None
        ):
            trace.add(
                "queue_wait",
                max(0.0, float(job.queue_wait_seconds)),
            )
        try:
            rows = self._execute_job(job, trace)
        except Exception as exc:
            if trace is not None:
                code = getattr(exc, "code", None)
                canceled = code == "57014" or "cancel" in str(exc).lower()
                trace.finish(
                    status="canceled" if canceled else "error",
                    code=code,
                    error=str(exc),
                )
            raise
        if trace is not None:
            resource_fields = resource_deltas(
                dml_stats_start,
                process_stats(os.getpid()),
            )
            resource_fields = {
                key: value
                for key, value in resource_fields.items()
                if trace.fields.get(key) is None
            }
            trace.finish(
                rows_affected=int(rows or 0),
                **resource_fields,
            )
        return int(rows or 0)

    def _execute_job(self, job: DmlJob, trace=None) -> int:
        spec = job.spec
        table = self._dml_table(spec.parts)
        if table is None:
            raise CatalogError(
                f"table '{spec.schema}.{spec.table}' does not exist"
            )

        if spec.kind == "reorder":
            with trace_stage(trace, "reorder"):
                remote_rows = self.reorder.execute(job, table)
            if remote_rows is None:
                raise CatalogError("DML worker pool is not configured")
            return remote_rows

        if table.partition_strategy and spec.kind != "insert":
            remote_rows = self._try_remote_partitioned_dml(
                job, table, trace=trace
            )
            if remote_rows is None:
                raise CatalogError("DML worker pool is not configured")
            return remote_rows

        if spec.kind == "insert":
            if table.partition_strategy:
                prefix = f"ingest-{job.operation_id}-"
                if any(
                    name.startswith(prefix)
                    for partition in table.partitions
                    for name in partition.files
                ):
                    return 0
                remote_rows = self._try_remote_partitioned_insert(
                    spec,
                    [job],
                    table,
                    user=job.user,
                    operation_id=job.operation_id,
                    trace=trace,
                )
                if remote_rows is None:
                    raise CatalogError("DML worker pool is not configured")
                return int(remote_rows[0])
            if f"dml-{job.operation_id}.parquet" in table.files:
                return 0
            remote_rows = self._try_remote_insert(
                spec,
                [job],
                table,
                user=job.user,
                operation_id=job.operation_id,
                trace=trace,
            )
            if remote_rows is None:
                raise CatalogError("DML worker pool is not configured")
            return int(remote_rows[0])

        remote_rows = self._try_remote_dml_rewrite(
            job, table, trace=trace
        )
        if remote_rows is None:
            raise CatalogError("DML worker pool is not configured")
        return remote_rows
