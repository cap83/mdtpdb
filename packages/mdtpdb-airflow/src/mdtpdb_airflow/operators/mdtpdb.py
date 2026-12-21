"""Airflow operators for loading data into MDTPDB over Arrow Flight."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pyarrow.csv as pa_csv
import pyarrow.json as pa_json
import pyarrow.parquet as pa_parquet
from airflow.sdk import BaseOperator

from mdtpdb_airflow.hooks.mdtpdb import MdtpdbFlightHook


class MdtpdbFlightLoadOperator(BaseOperator):
    """Load a local Arrow-readable file into MDTPDB using Flight ``do_put``.

    Supported source formats are Parquet, CSV and newline-delimited JSON.
    The source file must be accessible on the Airflow worker. Loading never
    uses PostgreSQL DML: the operator calls ``MdtpFlightClient.put`` and the
    server writes the parquet part itself.

    :param mdtpdb_conn_id: Airflow connection id with connection type ``mdtpdb``.
    :param source_path: Local Parquet/CSV/JSONL path, or a Parquet directory.
    :param table: Target table name.
    :param source_format: ``parquet``, ``csv`` or ``json``; inferred from the
        file suffix (or Parquet for a directory) when omitted.
    :param database: Override the database from the Airflow connection.
    :param schema: Override the target schema (default ``public``).
    :param mode: ``append`` (default) or ``overwrite``.
    :param compression: Optional Flight stream compression: ``lz4`` or ``zstd``.
    :param request_id: Explicit idempotency key. When omitted and
        ``idempotent=True``, a stable key is derived from the Airflow DAG run,
        task, map index, source path and table.
    :param idempotent: Derive a stable request id when ``request_id`` is not set.
    """

    template_fields = (
        "source_path",
        "table",
        "database",
        "schema",
        "request_id",
    )
    template_fields_renderers = {"source_path": "sql", "request_id": "sql"}
    ui_color = "#f4a261"

    def __init__(
        self,
        *,
        mdtpdb_conn_id: str = "mdtpdb_default",
        source_path: str,
        table: str,
        source_format: str | None = None,
        database: str | None = None,
        schema: str | None = None,
        mode: str = "append",
        compression: str | None = None,
        request_id: str | None = None,
        idempotent: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        if mode not in {"append", "overwrite"}:
            raise ValueError("mode must be 'append' or 'overwrite'")
        if compression not in {None, "lz4", "zstd"}:
            raise ValueError("compression must be one of None, 'lz4', 'zstd'")
        self.mdtpdb_conn_id = mdtpdb_conn_id
        self.source_path = source_path
        self.table = table
        self.source_format = source_format
        self.database = database
        self.schema = schema
        self.mode = mode
        self.compression = compression
        self.request_id = request_id
        self.idempotent = idempotent

    def _load_table(self):
        path = Path(self.source_path)
        source_format = self.source_format
        if source_format is None:
            if path.is_dir():
                source_format = "parquet"
            else:
                source_format = path.suffix.lower().lstrip(".")

        source_format = source_format.lower()
        if source_format in {"parquet", "pq"}:
            return pa_parquet.read_table(str(path))
        if source_format == "csv":
            return pa_csv.read_csv(str(path))
        if source_format in {"json", "jsonl", "ndjson"}:
            return pa_json.read_json(str(path))
        raise ValueError(
            f"Unsupported source format {source_format!r}; "
            "use parquet, csv or json"
        )

    def _stable_request_id(self, context: dict[str, Any]) -> str:
        dag_run = context.get("dag_run")
        run_id = getattr(dag_run, "run_id", None) or context.get("run_id", "")
        task_instance = context.get("ti") or context.get("task_instance")
        map_index = getattr(task_instance, "map_index", 0)
        task_id = getattr(task_instance, "task_id", None) or self.task_id
        dag_id = self.dag_id or getattr(dag_run, "dag_id", "")
        key = (
            f"mdtpdb-airflow:{dag_id}:{run_id}:{task_id}:{map_index}:"
            f"{self.table}:{self.source_path}"
        )
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        arrow_table = self._load_table()

        request_id = self.request_id
        if request_id is None and self.idempotent:
            request_id = self._stable_request_id(context)

        hook = MdtpdbFlightHook(self.mdtpdb_conn_id)
        with hook.get_client(
            database=self.database,
            schema=self.schema,
        ) as client:
            result = client.put(
                arrow_table,
                self.table,
                database=self.database,
                schema=self.schema,
                mode=self.mode,
                compression=self.compression,
                request_id=request_id,
            )

        self.log.info(
            "Loaded %s rows into %s.%s.%s via Arrow Flight "
            "(mode=%s, request_id=%s)",
            result.get("rows", arrow_table.num_rows),
            result.get("database", self.database or "<default>"),
            result.get("schema", self.schema or "<default>"),
            self.table,
            self.mode,
            request_id,
        )
        return result
