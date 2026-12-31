# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server DML queue, Flight ingest and compaction adapters."""

from __future__ import annotations

import shutil
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.dml.scheduler.queue import DmlJob, parse_dml
from mdtpdb.dml.scheduler.write_service import DmlQueueClient
from mdtpdb.runtime.idempotency import normalize_request_id, operation_token
from mdtpdb.runtime.logger import log
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.storage.files.store import FileStore
from mdtpdb.storage.json_types import (
    json_schema_column_names,
    prepare_json_input,
)
from mdtpdb.storage.list_types import validate_list_columns
from mdtpdb.storage.type_codecs import prepare_type_input


class ServerDmlMixin:
    """Server mixin for DML submission, WAL reset, ingest and compaction."""

    def _dml_queue_pending(self) -> bool:
        queue = getattr(self, "dml_queue", None)
        return bool(queue is not None and queue.has_pending())

    def cancel_dml_job(self, operation_id: str) -> bool:
        """Signal the coordinator's active DML worker for a running job."""
        executor = getattr(self, "dml_executor", None)
        if executor is None:
            return False
        return bool(executor.cancel(str(operation_id)))

    def cancel_dml(
        self,
        operation_id: str,
        user: str | None = None,
    ) -> dict:
        """Cancel a queued/running DML job (owner or superuser)."""
        queue = getattr(self, "dml_queue", None)
        if queue is None:
            raise RewriteError(
                "DML queue is not available",
                "55000",
            )
        operation_id = str(operation_id)
        job = queue.job(operation_id)
        if job is None:
            raise RewriteError(
                f"DML operation not found: {operation_id}",
                "42704",
            )
        job_user = str(job.get("user_name") or "")
        if not self.is_superuser(user) and job_user.lower() != str(
            user or ""
        ).lower():
            raise RewriteError(
                "permission denied to cancel this DML operation",
                "42501",
            )
        return queue.cancel(operation_id)

    def execute_queued_dml(self, payload: dict) -> int:
        """Execute one permanent job queued by the write scheduler."""
        self.assert_writable("DML")
        spec = parse_dml(
            str(payload.get("sql") or ""),
            self.metadata,
            payload.get("user"),
            payload.get("database"),
        )
        if spec is None:
            raise RewriteError(
                "DML target is no longer available",
                "XX000",
            )
        job = DmlJob(
            operation_id=str(payload.get("operation_id") or ""),
            spec=spec,
            user=payload.get("user"),
            queue_wait_seconds=payload.get("queue_wait_seconds"),
        )
        admission = getattr(self, "admission", None)
        if admission is not None:
            admission.acquire()
        try:
            return int(self.dml_executor.execute_job(job) or 0)
        finally:
            if admission is not None:
                admission.release()

    def execute_queued_dml_batch(self, payloads: list[dict]) -> list[int]:
        """Execute an INSERT batch queued by the write scheduler."""
        self.assert_writable("DML")
        jobs = []
        for payload in payloads:
            spec = parse_dml(
                str(payload.get("sql") or ""),
                self.metadata,
                payload.get("user"),
                payload.get("database"),
            )
            if spec is None:
                raise RewriteError(
                    "DML target is no longer available",
                    "XX000",
                )
            jobs.append(
                DmlJob(
                    operation_id=str(payload.get("operation_id") or ""),
                    spec=spec,
                    user=payload.get("user"),
                    queue_wait_seconds=payload.get("queue_wait_seconds"),
                )
            )
        admission = getattr(self, "admission", None)
        if admission is not None:
            admission.acquire()
        try:
            return [
                int(value or 0)
                for value in self.dml_executor.execute_insert_batch(jobs)
            ]
        finally:
            if admission is not None:
                admission.release()

    def reset_dml_wal(self, user: str | None = None) -> dict:
        """Superuser-only emergency reset of the DML queue/WAL."""
        self.assert_writable("DML WAL reset")
        if not self.is_superuser(user):
            raise PermissionError("DML WAL reset requires superuser")
        return self.dml_queue.reset_wal()

    def submit_dml(
        self,
        sql: str,
        user: str | None = None,
        database: str | None = None,
        temp_tables=None,
    ) -> DmlJob | None:
        """Validate and enqueue permanent-table DML.

        Returns ``None`` for non-DML or temp-table statements so the PG
        frontend can use the normal session path.  A job with ``WAIT`` blocks
        here until its queue turn and completion.
        """
        spec = parse_dml(
            sql, self.metadata, user, database, temp_tables=temp_tables
        )
        if spec is None:
            return None
        self.assert_writable("DML")

        job = self.dml_queue.submit(spec, user)
        # The protocol gateway performs WAIT polling with small RPC calls.
        # Keeping the coordinator RPC non-blocking allows jobs to run longer
        # than the 10-minute control-plane timeout.
        job.wait_requested = bool(spec.wait)
        job.wait_timeout = spec.wait_timeout
        return job

    def get_dml_job(self, operation_id: str) -> dict | None:
        """Poll the current scheduler row for one operation."""
        return self.dml_queue.job(operation_id)

    @staticmethod
    def _ingest_target(payload: dict) -> tuple[str, str, str | None, str | None, list[str]]:
        name = (payload.get("table") or "").strip()
        if not name:
            raise ValueError("do_put: 'table' is required")

        mode = (payload.get("mode") or "append").lower()
        if mode not in ("append", "overwrite"):
            raise ValueError("do_put: mode must be 'append' or 'overwrite'")

        database = payload.get("database") or None
        schema = payload.get("schema") or None

        if database and schema:
            parts = [database, schema, name]
        elif schema:
            parts = [schema, name]
        else:
            parts = [name]
        return name, mode, database, schema, parts

    def _commit_prepared_ingest(
        self,
        prepared: dict,
        data,
        *,
        user: str | None,
        mode: str,
    ) -> dict:
        data = prepare_type_input(
            data,
            list(prepared.get("column_types") or []),
        )
        json_columns = list(prepared.get("json_columns") or [])
        if prepared.get("registered") and not json_columns:
            json_columns = json_schema_column_names(data.schema)
        data = prepare_json_input(
            data,
            json_columns,
            validate=True,
        )
        list_types = prepared.get("list_types") or {}
        if list_types:
            validate_list_columns(data, list_types)
        try:
            FileStore.write_parquet_atomic(
                data,
                prepared["file_path"],
                compression=self.config.parquet.compression,
            )
        except Exception as exc:
            raise CatalogError(
                f"cannot write parquet '{prepared['file_path']}': {exc}"
            ) from exc
        result = self.catalog.commit_ingest(
            prepared,
            rows=int(data.num_rows),
            column_count=int(data.num_columns),
            user=user,
            mode=mode,
        )
        result["bytes"] = int(getattr(data, "nbytes", 0) or 0)
        return result

    def prepare_ingest_stream(self, payload: dict, schema, user: str | None = None) -> dict:
        """Prepare an ingestion target for a direct gateway-to-worker stream."""
        name, mode, database, schema_name, parts = self._ingest_target(payload)
        if_not_exist = payload.get("if_not_exist")
        if_exists = payload.get("if_exists")
        if if_not_exist or if_exists:
            exists = bool(self.catalog.table_exists(parts, database))
            if exists and str(if_exists).lower() == "fail":
                raise CatalogError(
                    f"table already exists: {'.'.join(parts)}"
                )
            if not exists and str(if_not_exist).lower() == "fail":
                raise CatalogError(
                    f"table does not exist: {'.'.join(parts)}"
                )
        column_count = len(schema) if schema is not None else 0
        if column_count <= 0:
            raise ValueError("do_put: input schema is required")
        request_id = normalize_request_id(payload.get("request_id"))
        operation_id = operation_token(request_id) if request_id else None
        prepared = self.catalog.prepare_ingest(
            parts,
            column_count=column_count,
            database_hint=database,
            user=user,
            mode=mode,
            operation_id=operation_id,
            reject_applied=True,
        )
        json_columns = list(prepared.get("json_columns") or [])
        if prepared.get("registered") and not json_columns:
            json_columns = json_schema_column_names(schema)
        state = {
            "user": user,
            "parts": list(parts),
            "mode": mode,
            "database_hint": database,
            "database": prepared["database"],
            "schema": prepared["schema"],
            "table": prepared["table"],
            "column_count": column_count,
            "prepared": prepared,
            "partitioned": bool(prepared.get("partitioned")),
            "request_id": request_id,
            "json_columns": json_columns,
            "list_types": dict(prepared.get("list_types") or {}),
            "column_types": list(prepared.get("column_types") or []),
        }
        if state["partitioned"]:
            operation_id = operation_id or uuid4().hex[:12]
            staging = (
                Path(prepared["location"]) / ".ingest-staging" / operation_id
            )
            state.update(
                {
                    "operation_id": operation_id,
                    "staging_dir": str(staging),
                    "metadata": encode_metadata(self.metadata),
                }
            )
        else:
            state.update(
                {
                    "operation_id": prepared.get("operation_id"),
                    "file_path": prepared["file_path"],
                }
            )
        return state

    def finish_ingest_stream(self, state: dict, worker_result: dict) -> dict:
        if state["partitioned"]:
            committed = self.catalog.commit_partitioned_ingest(
                state["parts"],
                worker_result.get("groups") or [],
                column_count=int(state["column_count"]),
                database_hint=state["database_hint"],
                user=state["user"],
                mode=state["mode"],
                operation_id=state["operation_id"],
            )
        else:
            committed = self.catalog.commit_ingest(
                state["prepared"],
                rows=int(worker_result.get("rows") or 0),
                column_count=int(state["column_count"]),
                user=state["user"],
                mode=state["mode"],
                operation_id=state["prepared"].get("operation_id"),
            )
        committed["bytes"] = int(worker_result.get("bytes") or 0)
        request_id = state.get("request_id")
        if request_id:
            try:
                self.catalog.record_request(
                    request_id,
                    "flight_ingest",
                    committed,
                )
            except Exception:
                log.exception(
                    "catalog: cannot record Flight ingest request %s",
                    request_id,
                )
        return committed

    def cleanup_ingest_stream(self, state: dict) -> None:
        staging = state.get("staging_dir")
        if staging:
            shutil.rmtree(staging, ignore_errors=True)
        request_id = state.get("request_id")
        if request_id:
            try:
                self.catalog.release_request(request_id)
            except Exception:
                log.exception(
                    "catalog: cannot release unfinished ingest request %s",
                    request_id,
                )

    def ingest_table(self, payload: dict, data, user: str | None = None) -> dict:
        """Load a table via Flight: parquet + registration in the catalog."""
        self.assert_writable("Flight ingestion")
        name, mode, database, schema, parts = self._ingest_target(payload)
        request_id = normalize_request_id(payload.get("request_id"))
        if request_id:
            previous = self.catalog.find_request(request_id)
            if previous is not None:
                return previous
        operation_id = operation_token(request_id) if request_id else None
        prepared = self.catalog.prepare_ingest(
            parts,
            column_count=int(data.num_columns),
            database_hint=database,
            user=user,
            mode=mode,
            operation_id=operation_id,
            reject_applied=True,
        )
        if prepared.get("partitioned"):
            # Partition routing still needs a data-plane worker; keep the
            # legacy single-call path until the partitioned job protocol is
            # implemented.
            json_columns = list(prepared.get("json_columns") or [])
            data = prepare_json_input(
                data,
                json_columns,
                validate=True,
            )
            result = self.catalog.ingest(
                parts,
                data,
                database_hint=database,
                user=user,
                mode=mode,
                operation_id=operation_id,
            )
        else:
            result = self._commit_prepared_ingest(
                prepared,
                data,
                user=user,
                mode=mode,
            )
        if request_id:
            try:
                self.catalog.record_request(
                    request_id,
                    "flight_ingest",
                    result,
                )
            except Exception:
                log.exception(
                    "catalog: cannot record Flight ingest request %s",
                    request_id,
                )
        return result

    def catalog_service_restarted(self) -> None:
        """Reattach coordinator state after the catalog child restarts."""
        log.warning(
            "catalog: service restarted; refreshing mirror and DML scheduler"
        )
        old_queue = getattr(self, "dml_queue", None)
        if old_queue is not None:
            try:
                old_queue.discard()
            except Exception:
                log.exception("catalog: old DML queue client close failed")
        try:
            self.refresh_metadata()
        except Exception:
            log.exception("catalog: mirror refresh after restart failed")
        flight_service = getattr(self, "flight_service", None)
        if flight_service is not None:
            try:
                flight_service.reacquire_reader_leases()
            except Exception:
                log.exception("catalog: reader lease reacquire failed")
        settings = getattr(self, "_dml_settings", None)
        wal_path = getattr(self, "_dml_wal_path", None)
        if settings is None or wal_path is None:
            log.error("catalog: DML scheduler settings are unavailable")
            return
        try:
            endpoints = self.catalog.attach_write_scheduler(
                asdict(settings),
                str(wal_path),
                self.dml_rpc.endpoints,
            )
            self.dml_queue = DmlQueueClient(
                endpoints,
                detach=self.catalog.detach_write_scheduler,
            )
            self.dml_queue.start()
        except Exception:
            log.exception(
                "catalog: cannot reattach DML write scheduler"
            )

    def compact(self, payload: dict) -> dict:
        """Manual compaction run (Flight action `compact`)."""
        self.assert_writable("compaction")
        return self.compaction.compact(
            database=payload.get("database") or None,
            schema=payload.get("schema") or None,
            table=payload.get("table") or None,
            force=bool(payload.get("force", True)),
        )
