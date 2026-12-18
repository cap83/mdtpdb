"""Server DML queue, Flight ingest and compaction adapters."""

from __future__ import annotations

import shutil
from itertools import chain
from pathlib import Path
from uuid import uuid4

import pyarrow as pa

from mdtpdb.catalog.errors import CatalogError
from mdtpdb.catalog.metadata_codec import encode_metadata
from mdtpdb.core.dml.queue import DmlJob, parse_dml
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.storage.files import FileStore


class ServerDmlMixin:
    """Server mixin for DML submission, WAL reset, ingest and compaction."""

    def _dml_queue_pending(self) -> bool:
        queue = getattr(self, "dml_queue", None)
        return bool(queue is not None and queue.has_pending())

    def execute_queued_dml(self, payload: dict) -> int:
        """Execute one permanent job queued by the write scheduler."""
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
        try:
            spec = parse_dml(
                sql, self.metadata, user, database, temp_tables=temp_tables
            )
        except RewriteError:
            raise
        if spec is None:
            return None

        job = self.dml_queue.submit(spec, user)
        if spec.wait:
            if not job.wait(spec.wait_timeout):
                raise RewriteError(
                    f"DML wait timeout after {spec.wait_timeout:g}s",
                    "57014",
                )
            if job.status != "succeeded":
                raise RewriteError(
                    job.error or "DML job failed",
                    job.error_code or "XX000",
                )
        return job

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
        try:
            FileStore.write_parquet_atomic(data, prepared["file_path"])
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

    def ingest_table(self, payload: dict, data, user: str | None = None) -> dict:
        """Load a table via Flight: parquet + registration in the catalog."""
        name, mode, database, schema, parts = self._ingest_target(payload)
        prepared = self.catalog.prepare_ingest(
            parts,
            column_count=int(data.num_columns),
            database_hint=database,
            user=user,
            mode=mode,
        )
        if prepared.get("partitioned"):
            # Partition routing still needs a data-plane worker; keep the
            # legacy single-call path until the partitioned job protocol is
            # implemented.
            return self.catalog.ingest(
                parts,
                data,
                database_hint=database,
                user=user,
                mode=mode,
            )
        return self._commit_prepared_ingest(
            prepared,
            data,
            user=user,
            mode=mode,
        )

    def ingest_reader(self, payload: dict, reader, user: str | None = None) -> dict:
        """Stream Flight Arrow batches to the ingestion worker."""
        name, mode, database, schema, parts = self._ingest_target(payload)

        def batches():
            # FlightStreamReader yields FlightStreamChunk objects, while a
            # direct Arrow reader yields RecordBatch instances.
            for chunk in reader:
                batch = getattr(chunk, "data", chunk)
                if batch is not None:
                    yield batch

        iterator = iter(batches())
        try:
            first = next(iterator)
        except StopIteration:
            data = reader.read_all()
            return self.ingest_table(payload, data, user=user)

        prepared = self.catalog.prepare_ingest(
            parts,
            column_count=int(first.num_columns),
            database_hint=database,
            user=user,
            mode=mode,
        )
        worker = getattr(self, "ingest_worker", None)
        if prepared.get("partitioned"):
            if worker is not None and hasattr(
                worker,
                "write_partitioned_stream",
            ):
                token = uuid4().hex[:12]
                staging = (
                    Path(prepared["location"]) / ".ingest-staging" / token
                )
                try:
                    result = worker.write_partitioned_stream(
                        metadata=encode_metadata(self.metadata),
                        database=prepared["database"],
                        schema=prepared["schema"],
                        table=prepared["table"],
                        staging_dir=str(staging),
                        operation_id=token,
                        batches=chain([first], iterator),
                    )
                    committed = self.catalog.commit_partitioned_ingest(
                        parts,
                        result["groups"],
                        column_count=int(first.num_columns),
                        database_hint=database,
                        user=user,
                        mode=mode,
                        operation_id=token,
                    )
                    committed["bytes"] = int(result.get("bytes") or 0)
                    return committed
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
            data = pa.Table.from_batches([first, *iterator])
            return self.catalog.ingest(
                parts,
                data,
                database_hint=database,
                user=user,
                mode=mode,
            )

        if worker is None:
            data = pa.Table.from_batches([first, *iterator])
            return self._commit_prepared_ingest(
                prepared,
                data,
                user=user,
                mode=mode,
            )

        result = worker.write_stream(
            prepared["file_path"],
            chain([first], iterator),
        )
        committed = self.catalog.commit_ingest(
            prepared,
            rows=int(result["rows"]),
            column_count=int(first.num_columns),
            user=user,
            mode=mode,
        )
        committed["bytes"] = int(result.get("bytes") or 0)
        return committed

    def compact(self, payload: dict) -> dict:
        """Manual compaction run (Flight action `compact`)."""
        return self.compaction.compact(
            database=payload.get("database") or None,
            schema=payload.get("schema") or None,
            table=payload.get("table") or None,
            force=bool(payload.get("force", True)),
        )
