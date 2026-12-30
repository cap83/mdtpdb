# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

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
import sqlglot
from sqlglot import exp

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.operations.service import CatalogError
from mdtpdb.dml.lookup import find_dml_table
from mdtpdb.dml.scheduler.queue import DmlJob
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import SessionContext, rewrite_sql
from mdtpdb.storage.files.store import FileStore
from mdtpdb.storage.json_types import json_column_names, with_json_columns
from mdtpdb.storage.type_codecs import storage_export_sql


class LocalDmlExecutor:
    """Per-worker DML rewrite helpers; runs only inside DML workers."""

    def __init__(
        self,
        metadata_getter: Callable[[], Metadata],
        *,
        file_prefilter: bool = False,
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    ) -> None:
        self._metadata_getter = metadata_getter
        self.file_prefilter = bool(file_prefilter)
        self.parquet_compression = normalize_parquet_compression(
            parquet_compression
        )

    @property
    def metadata(self) -> Metadata:
        return self._metadata_getter()

    def _dml_table(self, parts: list[str]):
        return find_dml_table(self.metadata, parts)

    @staticmethod
    def _q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    @staticmethod
    def _json_ready(data: pa.Table, table) -> pa.Table:
        return with_json_columns(data, json_column_names(table.columns))

    def create_insert_table(self, connection, table) -> None:
        """Create the per-request temporary table with target column types."""
        definitions = ", ".join(
            f"{self._q(column.name)} {column.data_type}"
            for column in table.columns
        )
        connection.execute(
            f"CREATE OR REPLACE TABLE __dmp_insert ({definitions})"
        )

    def _insert_source_sql(self, job: DmlJob) -> str:
        spec = job.spec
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
        return source_sql

    def insert_into_table(self, connection, job: DmlJob, table) -> None:
        """Append one INSERT job to the shared temporary table."""
        spec = job.spec
        source_sql = self._insert_source_sql(job)
        columns = spec.target_columns or [
            column.name for column in table.columns
        ]
        column_sql = ", ".join(self._q(name) for name in columns)
        connection.execute(
            f"INSERT INTO __dmp_insert ({column_sql}) {source_sql}"
        )

    @staticmethod
    def insert_row_count(connection) -> int:
        row = connection.execute(
            "SELECT count(*) FROM __dmp_insert"
        ).fetchone()
        return int(row[0] or 0) if row else 0

    def execute_insert_jobs(
        self,
        connection,
        jobs: list[DmlJob],
        table,
    ) -> list[int]:
        """Execute a batch of INSERT jobs into one temporary table."""
        self.create_insert_table(connection, table)
        counts: list[int] = []
        previous = 0
        for job in jobs:
            self.insert_into_table(connection, job, table)
            current = self.insert_row_count(connection)
            counts.append(current - previous)
            previous = current
        return counts


    def _selected_insert_columns(self, spec, table) -> list:
        names = spec.target_columns or [column.name for column in table.columns]
        by_name = {column.name.lower(): column for column in table.columns}
        selected = []
        seen = set()
        for name in names:
            column = by_name.get(str(name).lower())
            if column is None:
                raise CatalogError(
                    f"column '{name}' does not exist in table "
                    f"'{table.name}'"
                )
            key = column.name.lower()
            if key in seen:
                raise CatalogError(
                    f"duplicate INSERT target column '{column.name}'"
                )
            seen.add(key)
            selected.append(column)
        return selected

    def create_insert_view(
        self,
        connection,
        jobs: list[DmlJob],
        table,
        *,
        view_name: str = "__dmp_insert_view",
        with_job_id: bool = False,
        job_column: str = "__mdp_job",
    ) -> str:
        """Create a lazy view that casts INSERT sources to the target schema.

        The view is consumed directly by ``COPY``, so a bulk INSERT does not
        materialize a temporary DuckDB table or an Arrow table.
        """
        if not jobs:
            raise ValueError("INSERT requires at least one job")
        job_views = []
        for job_index, job in enumerate(jobs):
            selected = self._selected_insert_columns(job.spec, table)
            source_view = f"{view_name}_src_{job_index}"
            job_view = f"{view_name}_job_{job_index}"
            source_columns = ", ".join(
                self._q(column.name) for column in selected
            )
            source_sql = self._insert_source_sql(job)
            connection.execute(
                f"CREATE TEMP VIEW {self._q(source_view)} "
                f"({source_columns}) AS {source_sql}"
            )
            selected_names = {
                column.name.lower() for column in selected
            }
            expressions = []
            for column in table.columns:
                if column.name.lower() in selected_names:
                    expressions.append(
                        f"CAST({self._q(column.name)} AS {column.data_type}) "
                        f"AS {self._q(column.name)}"
                    )
                else:
                    expressions.append(
                        f"CAST(NULL AS {column.data_type}) "
                        f"AS {self._q(column.name)}"
                    )
            if with_job_id:
                expressions.append(
                    f"CAST({job_index} AS INTEGER) "
                    f"AS {self._q(job_column)}"
                )
            connection.execute(
                f"CREATE TEMP VIEW {self._q(job_view)} AS "
                f"SELECT {', '.join(expressions)} "
                f"FROM {self._q(source_view)}"
            )
            job_views.append(job_view)
        combined = " UNION ALL ".join(
            f"SELECT * FROM {self._q(name)}" for name in job_views
        )
        connection.execute(
            f"CREATE TEMP VIEW {self._q(view_name)} AS {combined}"
        )
        return view_name

    @staticmethod
    def view_job_counts(
        connection,
        view_name: str,
        job_column: str,
        job_count: int,
    ) -> list[int]:
        rows = connection.execute(
            f"SELECT {LocalDmlExecutor._q(job_column)}, count(*) "
            f"FROM {LocalDmlExecutor._q(view_name)} GROUP BY 1"
        ).fetchall()
        counts = [0] * job_count
        for job_id, count in rows:
            index = int(job_id)
            if 0 <= index < job_count:
                counts[index] = int(count)
        return counts

    def insert_export_sql(self, query_sql: str, table) -> str:
        """Apply the managed-parquet storage representation to a query."""
        columns = [
            {"name": column.name, "data_type": column.data_type}
            for column in table.columns
        ]
        return storage_export_sql(query_sql, columns)

    def _insert_rows(self, connection, job: DmlJob, table) -> pa.Table:
        """Compatibility helper: execute one job and return Arrow rows."""
        self.create_insert_table(connection, table)
        self.insert_into_table(connection, job, table)
        data = connection.execute(
            "SELECT * FROM __dmp_insert"
        ).to_arrow_table()
        return self._json_ready(data, table)

    def _dml_expression(self, spec, job):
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
        return modified, target

    def _rewrite_dml_statement(self, spec, job) -> str:
        modified, target = self._dml_expression(spec, job)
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

    def _prefilter_file_names(
        self,
        connection,
        spec,
        job,
        files: dict[str, Path],
    ) -> set[str] | None:
        """Return manifest names whose files match the DML predicate.

        ``None`` means "use every file" (filter disabled or no predicate).
        The query reads only the file-name column plus the predicate columns;
        it is still a scan over all candidate files, but avoids repeated
        per-file DML statements for files that cannot match.
        """
        if not self.file_prefilter or not files:
            return None
        modified, target = self._dml_expression(spec, job)
        where = modified.args.get("where")
        extra_sources = []
        using = modified.args.get("using")
        if isinstance(using, list):
            extra_sources.extend(item.copy() for item in using)
        from_ = modified.args.get("from_") or modified.args.get("from")
        if isinstance(from_, exp.From) and from_.this is not None:
            extra_sources.append(from_.this.copy())
        if (where is None or where.this is None) and not extra_sources:
            return None

        alias = target.alias_or_name or spec.table
        alias_sql = exp.to_identifier(alias).sql(dialect=MdtpDuckDB)
        parts = [
            f"SELECT DISTINCT {alias_sql}.filename",
            f"FROM __dmp_files AS {alias_sql}",
        ]
        for item in extra_sources:
            parts.append(", " + item.sql(dialect=MdtpDuckDB))
        if where is not None:
            parts.append(where.sql(dialect=MdtpDuckDB))
        query = rewrite_sql(
            " ".join(parts),
            self.metadata,
            SessionContext(user=job.user, database=spec.database),
            temp_tables={"__dmp_files"},
            implicit_alias=True,
        )
        parsed = sqlglot.parse_one(query, read=MdtpDuckDB)
        paths = [str(path) for path in files.values()]
        source = exp.Table(
            this=exp.Anonymous(
                this="read_parquet",
                expressions=[
                    exp.Array(
                        expressions=[
                            exp.Literal.string(path) for path in paths
                        ]
                    ),
                    exp.EQ(
                        this=exp.Identifier(this="filename"),
                        expression=exp.Boolean(this=True),
                    ),
                ],
            )
        )
        for table_ref in parsed.find_all(exp.Table):
            if table_ref.name.lower() == "__dmp_files":
                table_ref.set("this", source.this)
                table_ref.set("db", None)
                table_ref.set("catalog", None)
                break
        try:
            rows = connection.execute(
                parsed.sql(dialect=MdtpDuckDB)
            ).fetchall()
        except Exception as exc:
            log.warning(
                "dml: file prefilter failed; using per-file scan: %s",
                exc,
            )
            return None
        by_path = {str(path): name for name, path in files.items()}
        matched = {
            by_path[str(row[0])]
            for row in rows
            if row and str(row[0]) in by_path
        }
        if len(matched) < len(rows):
            # DuckDB may normalize separators/symlinks; fall back to basename
            # only for unmatched paths whose name is unambiguous.
            by_name: dict[str, list[str]] = {}
            for name, path in files.items():
                by_name.setdefault(Path(path).name, []).append(name)
            for row in rows:
                if not row or not row[0] or str(row[0]) in by_path:
                    continue
                names = by_name.get(Path(str(row[0])).name) or []
                if len(names) == 1:
                    matched.add(names[0])
        return matched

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
                file_map = {
                    name: partition_folder / name for name in expected
                }
                affected_names = self._prefilter_file_names(
                    connection,
                    spec,
                    job,
                    file_map,
                )
                if affected_names is not None and not affected_names:
                    continue
                staged: dict[str, Path] = {}
                new_files: list[str] = []
                deleted = 0
                changed = False
                for index, name in enumerate(expected):
                    if (
                        affected_names is not None
                        and name not in affected_names
                    ):
                        new_files.append(name)
                        continue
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
                    data = self._json_ready(
                        connection.execute(
                            "SELECT * FROM __dmp_file"
                        ).to_arrow_table(),
                        table,
                    )
                    new_name = f"{prefix}{partition.name}-{index:06d}.parquet"
                    staged_path = staging / new_name
                    FileStore.write_parquet_atomic(
                        data,
                        staged_path,
                        compression=self.parquet_compression,
                    )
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
        file_map = {
            name: folder_path / name for name in table.files
        }
        affected_names = self._prefilter_file_names(
            connection,
            spec,
            job,
            file_map,
        )
        try:
            for index, name in enumerate(table.files):
                if (
                    affected_names is not None
                    and name not in affected_names
                ):
                    new_files.append(name)
                    continue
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
                data = self._json_ready(
                    connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).to_arrow_table(),
                    table,
                )
                new_name = f"{prefix}{index:06d}.parquet"
                staged_path = staging / new_name
                FileStore.write_parquet_atomic(
                    data,
                    staged_path,
                    compression=self.parquet_compression,
                )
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
                data = self._json_ready(
                    connection.execute(
                        "SELECT * FROM __dmp_file"
                    ).to_arrow_table(),
                    table,
                )
                new_name = f"{prefix}empty.parquet"
                staged_path = staging / new_name
                FileStore.write_parquet_atomic(
                    data,
                    staged_path,
                    compression=self.parquet_compression,
                )
                staged[new_name] = staged_path
                new_files.append(new_name)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return rows_affected, new_files, staged, staging
