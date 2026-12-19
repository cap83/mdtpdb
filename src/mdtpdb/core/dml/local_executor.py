"""Worker-side DuckDB/parquet helpers for permanent DML.

This module must only be imported by data-worker processes. The coordinator
uses ``DmlExecutor`` and never opens DuckDB or writes parquet itself.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

import duckdb
import pyarrow as pa
from sqlglot import exp

from mdtpdb.catalog.metadata import Metadata
from mdtpdb.catalog.service import CatalogError
from mdtpdb.core.dml.lookup import find_dml_table
from mdtpdb.core.dml.queue import DmlJob
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import SessionContext, rewrite_sql
from mdtpdb.storage.files import FileStore


class LocalDmlExecutor:
    """Per-worker DML rewrite helpers; runs only inside DML workers."""

    def __init__(self, metadata_getter: Callable[[], Metadata]) -> None:
        self._metadata_getter = metadata_getter

    @property
    def metadata(self) -> Metadata:
        return self._metadata_getter()

    def _dml_table(self, parts: list[str]):
        return find_dml_table(self.metadata, parts)

    @staticmethod
    def _q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def _insert_rows(self, connection, job: DmlJob, table) -> pa.Table:
        spec = job.spec
        definitions = ", ".join(
            f"{self._q(column.name)} {column.data_type}"
            for column in table.columns
        )
        connection.execute(
            f"CREATE OR REPLACE TABLE __dmp_insert ({definitions})"
        )
        source = spec.source
        if source is None:
            raise CatalogError("INSERT has no source")
        source_sql = source.sql(dialect=MdtpDuckDB)
        if isinstance(source, exp.Select):
            source_sql = rewrite_sql(
                source_sql,
                self.metadata,
                SessionContext(user=job.user, database=spec.database),
            )
        columns = spec.target_columns or [column.name for column in table.columns]
        column_sql = ", ".join(self._q(name) for name in columns)
        connection.execute(
            f"INSERT INTO __dmp_insert ({column_sql}) {source_sql}"
        )
        return connection.execute(
            "SELECT * FROM __dmp_insert"
        ).fetch_arrow_table()

    def _rewrite_dml_statement(self, spec, job) -> str:
        modified = spec.expression.copy()
        target = modified.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table) and not target.args.get("alias"):
            original_name = target.name
            target_name = (original_name or "").lower()
            target_db = (target.db or "").lower()
            target_catalog = (target.catalog or "").lower()
            target.set(
                "alias",
                exp.TableAlias(this=exp.to_identifier(original_name)),
            )
            for column in modified.find_all(exp.Column):
                if (column.table or "").lower() != target_name:
                    continue
                if target_db and (column.db or "").lower() != target_db:
                    continue
                if target_catalog and (column.catalog or "").lower() != target_catalog:
                    continue
                column.set("db", None)
                column.set("catalog", None)
        target.set("this", exp.Identifier(this="__dmp_file"))
        target.set("db", None)
        target.set("catalog", None)
        return rewrite_sql(
            modified.sql(dialect=MdtpDuckDB),
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            temp_tables={"__dmp_file"},
            implicit_alias=True,
        )

    def prepare_partitioned_dml(
        self,
        connection,
        job: DmlJob,
        table,
        folder_path: Path,
        candidates,
    ) -> tuple[int, dict[str, dict], Path]:
        spec = job.spec
        prefix = f"dml-{job.operation_id}-"
        dml_sql = self._rewrite_dml_statement(spec, job)
        staging = folder_path / ".dml-staging" / job.operation_id
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        replacements: dict[str, dict] = {}
        rows_affected = 0
        try:
            for partition in sorted(candidates, key=lambda item: item.name):
                if not partition.files:
                    continue
                partition_folder = folder_path / (
                    partition.directory or f"partitions/{partition.name}"
                )
                expected = list(partition.files)
                staged: dict[str, Path] = {}
                new_files: list[str] = []
                deleted = 0
                changed = False
                for index, name in enumerate(expected):
                    source_path = partition_folder / name
                    connection.execute(
                        "CREATE OR REPLACE TABLE __dmp_file AS "
                        f"SELECT * FROM read_parquet("
                        f"{exp.Literal.string(str(source_path)).sql(dialect=MdtpDuckDB)})"
                    )
                    affected = connection.execute(
                        dml_sql + " RETURNING 1"
                    ).fetchall()
                    if not affected:
                        new_files.append(name)
                        continue
                    changed = True
                    rows_affected += len(affected)
                    if spec.kind == "delete":
                        remaining = connection.execute(
                            "SELECT count(*) FROM __dmp_file"
                        ).fetchone()[0]
                        deleted += len(affected)
                        if remaining == 0:
                            continue
                    data = connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).fetch_arrow_table()
                    new_name = f"{prefix}{partition.name}-{index:06d}.parquet"
                    staged_path = staging / new_name
                    FileStore.write_parquet_atomic(data, staged_path)
                    staged[new_name] = staged_path
                    new_files.append(new_name)
                if not changed:
                    continue
                new_rows = (
                    max(0, partition.rows - deleted)
                    if spec.kind == "delete"
                    else partition.rows
                )
                new_bytes = 0
                for name in new_files:
                    final = staged.get(name) or (partition_folder / name)
                    new_bytes += final.stat().st_size
                replacements[partition.name] = {
                    "expected_files": expected,
                    "new_files": new_files,
                    "staged_files": staged,
                    "rows": new_rows,
                    "file_bytes": new_bytes,
                    "old_files": [
                        name for name in expected if name not in new_files
                    ],
                }
            return rows_affected, replacements, staging
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def prepare_nonpartitioned_dml(
        self,
        connection,
        job: DmlJob,
        table,
        folder_path: Path,
    ) -> tuple[int, list[str], dict[str, Path], Path] | None:
        spec = job.spec
        if not table.files:
            raise CatalogError(
                "permanent DML requires a managed table with a file manifest"
            )
        prefix = f"dml-{job.operation_id}-"
        if any(name.startswith(prefix) for name in table.files):
            return None
        dml_sql = self._rewrite_dml_statement(spec, job)
        staging = folder_path / ".dml-staging" / job.operation_id
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        new_files: list[str] = []
        staged: dict[str, Path] = {}
        rows_affected = 0
        try:
            for index, name in enumerate(table.files):
                source_path = folder_path / name
                connection.execute(
                    "CREATE OR REPLACE TABLE __dmp_file AS "
                    f"SELECT * FROM read_parquet("
                    f"{exp.Literal.string(str(source_path)).sql(dialect=MdtpDuckDB)})"
                )
                affected = connection.execute(
                    dml_sql + " RETURNING 1"
                ).fetchall()
                if not affected:
                    new_files.append(name)
                    continue
                rows_affected += len(affected)
                if spec.kind == "delete":
                    remaining = connection.execute(
                        "SELECT count(*) FROM __dmp_file"
                    ).fetchone()[0]
                    if remaining == 0:
                        continue
                data = connection.execute(
                    "SELECT * FROM __dmp_file"
                ).fetch_arrow_table()
                new_name = f"{prefix}{index:06d}.parquet"
                staged_path = staging / new_name
                FileStore.write_parquet_atomic(data, staged_path)
                staged[new_name] = staged_path
                new_files.append(new_name)
            if not new_files:
                definitions = ", ".join(
                    f"{self._q(column.name)} {column.data_type}"
                    for column in table.columns
                )
                connection.execute(
                    f"CREATE OR REPLACE TABLE __dmp_file ({definitions})"
                )
                data = connection.execute(
                    "SELECT * FROM __dmp_file"
                ).fetch_arrow_table()
                new_name = f"{prefix}empty.parquet"
                staged_path = staging / new_name
                FileStore.write_parquet_atomic(data, staged_path)
                staged[new_name] = staged_path
                new_files.append(new_name)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return rows_affected, new_files, staged, staging
