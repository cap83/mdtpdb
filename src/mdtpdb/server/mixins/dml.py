"""Server DML queue, Flight ingest and compaction adapters."""

from __future__ import annotations

from mdtpdb.catalog.errors import CatalogError
from mdtpdb.core.dml.queue import DmlJob, parse_dml
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.storage.files import FileStore


class ServerDmlMixin:
    """Server mixin for DML submission, WAL reset, ingest and compaction."""

    def _dml_queue_pending(self) -> bool:
        queue = getattr(self, "dml_queue", None)
        return bool(queue is not None and queue.has_pending())

    def _recover_dml_spec(self, record: dict):
        spec = parse_dml(
            record["sql"],
            self.metadata,
            record.get("user"),
            record.get("database"),
        )
        if spec is None:
            raise RuntimeError("recovered DML target is no longer available")
        return spec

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

    def ingest_table(self, payload: dict, data, user: str | None = None) -> dict:
        """Load a table via Flight: parquet + registration in the catalog."""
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
        try:
            FileStore.write_parquet_atomic(data, prepared["file_path"])
        except Exception as exc:
            raise CatalogError(
                f"cannot write parquet '{prepared['file_path']}': {exc}"
            ) from exc
        return self.catalog.commit_ingest(
            prepared,
            rows=int(data.num_rows),
            column_count=int(data.num_columns),
            user=user,
            mode=mode,
        )

    def compact(self, payload: dict) -> dict:
        """Manual compaction run (Flight action `compact`)."""
        return self.compaction.compact(
            database=payload.get("database") or None,
            schema=payload.get("schema") or None,
            table=payload.get("table") or None,
            force=bool(payload.get("force", True)),
        )
