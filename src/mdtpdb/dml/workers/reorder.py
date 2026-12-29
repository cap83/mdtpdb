# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Worker-side parquet rewrite for ``ALTER TABLE ... REORDER BY``.

The worker only reads the metadata snapshot and writes staged sorted files.
The coordinator owns leases, manifest swaps, old-file cleanup and WAL state,
matching the existing DML rewrite architecture.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import duckdb

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.codec import decode_metadata
from mdtpdb.dml.lookup import find_dml_table
from mdtpdb.dml.workers.cancellation import DmlCancelled, watch_cancellation
from mdtpdb.dml.scheduler.queue import parse_dml
from mdtpdb.runtime.worker_limits import configure_duckdb_connection
from mdtpdb.sql.text import quote_string_literal
from mdtpdb.storage.files.store import fsync_directory, fsync_file
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    duckdb_compression,
    normalize_parquet_compression,
)


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _order_clause(order_by: list[dict]) -> str:
    if not order_by:
        raise CatalogError("REORDER BY has no columns")
    parts: list[str] = []
    for item in order_by:
        column = str(item.get("column") or "")
        direction = str(item.get("direction") or "ASC").upper()
        nulls = str(item.get("nulls") or "NULLS LAST").upper()
        if not column:
            raise CatalogError("REORDER BY column name is empty")
        if direction not in ("ASC", "DESC"):
            raise CatalogError(f"REORDER BY direction is invalid: {direction}")
        if nulls not in ("NULLS FIRST", "NULLS LAST"):
            raise CatalogError(f"REORDER BY NULLS order is invalid: {nulls}")
        parts.append(f"{_quote_ident(column)} {direction} {nulls}")
    return ", ".join(parts)


def _table_folder(metadata, spec, table) -> Path:
    folder = table.location
    if folder:
        return Path(folder)
    database = metadata.databases.get(spec.database)
    if database is None:
        database = next(
            (
                candidate
                for candidate in metadata.databases.values()
                if candidate.name.lower() == spec.database.lower()
            ),
            None,
        )
    if database is None:
        raise CatalogError(f"database '{spec.database}' does not exist")
    return Path(database.location) / spec.schema / spec.table


def _reorder_context(payload: dict):
    metadata = decode_metadata(payload.get("metadata"))
    raw_job = payload.get("job")
    if not isinstance(raw_job, dict):
        raise ValueError("reorder job must be an object")
    sql = raw_job.get("sql")
    if not isinstance(sql, str) or not sql:
        raise ValueError("reorder job SQL is required")
    user = raw_job.get("user")
    database = raw_job.get("database")
    operation_id = str(raw_job.get("operation_id") or "")
    if not operation_id:
        raise ValueError("reorder job operation_id is required")
    spec = parse_dml(
        sql,
        metadata,
        user,
        database,
        temp_tables=None,
    )
    if spec is None or spec.kind != "reorder":
        raise CatalogError("worker received a non-REORDER DML job")
    table = find_dml_table(metadata, spec.parts)
    if table is None:
        raise CatalogError(
            f"table '{spec.schema}.{spec.table}' does not exist"
        )
    return metadata, spec, table, operation_id


def _write_sorted_parquet(
    connection,
    source_files: list[Path],
    staged_path: Path,
    order_by: list[dict],
    *,
    parquet_compression: str,
) -> int:
    if not source_files:
        raise CatalogError("REORDER requires at least one source file")
    staged_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path.unlink(missing_ok=True)
    sources = ", ".join(
        quote_string_literal(str(path)) for path in source_files
    )
    order_sql = _order_clause(order_by)
    sql = (
        "COPY (SELECT * FROM read_parquet([{}]) ORDER BY {}) "
        "TO {} (FORMAT PARQUET, COMPRESSION {})"
    ).format(
        sources,
        order_sql,
        quote_string_literal(str(staged_path)),
        duckdb_compression(parquet_compression),
    )
    row = connection.execute(sql).fetchone()
    fsync_file(staged_path)
    fsync_directory(staged_path.parent)
    return int(row[0]) if row else 0


def execute_reorder_payload(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
    cancel_event=None,
) -> dict:
    """Rewrite all files of a non-partitioned managed table in sort order."""
    metadata, spec, table, operation_id = _reorder_context(payload)
    if table.partition_strategy:
        raise CatalogError(
            "non-partitioned REORDER received a partitioned table"
        )
    folder = _table_folder(metadata, spec, table)
    if not table.files:
        return {
            "already_applied": False,
            "rows": 0,
            "new_files": [],
            "staged": [],
            "staging": None,
        }

    new_name = f"reorder-{operation_id}.parquet"
    if new_name in table.files:
        return {"already_applied": True}

    staging = folder / ".reorder-staging" / operation_id
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    staged_path = staging / new_name
    compression = normalize_parquet_compression(parquet_compression)
    connection = duckdb.connect(":memory:")
    configure_duckdb_connection(
        connection,
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    try:
        with watch_cancellation(connection, cancel_event):
            # Explicit ORDER BY defines the output order; disabling insertion-order
            # preservation lets DuckDB use its lower-memory COPY path.
            connection.execute("SET preserve_insertion_order=false")
            rows = _write_sorted_parquet(
                connection,
                [folder / name for name in table.files],
                staged_path,
                spec.order_by,
                parquet_compression=compression,
            )
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        connection.close()
    if cancel_event is not None and cancel_event.is_set():
        shutil.rmtree(staging, ignore_errors=True)
        raise DmlCancelled("DML operation canceled")

    return {
        "already_applied": False,
        "rows": rows,
        "new_files": [new_name],
        "staged": [{"name": new_name, "path": str(staged_path)}],
        "staging": str(staging),
    }


def execute_partitioned_reorder_payload(
    payload: dict,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
    temp_directory: str | None = None,
    cancel_event=None,
) -> dict:
    """Rewrite each selected active partition independently in sort order."""
    metadata, spec, table, operation_id = _reorder_context(payload)
    if not table.partition_strategy:
        raise CatalogError("partitioned REORDER requires a partitioned table")
    candidate_names = payload.get("candidate_names") or []
    if not isinstance(candidate_names, list):
        raise ValueError("candidate_names must be a list")
    wanted = {str(name) for name in candidate_names}
    candidates = sorted(
        (
            partition
            for partition in table.partitions
            if partition.name in wanted
            and getattr(partition, "state", "active") == "active"
            and partition.files
        ),
        key=lambda item: item.name,
    )
    if not candidates:
        return {
            "already_applied": False,
            "rows": 0,
            "replacements": [],
            "staging": None,
        }

    prefix = f"reorder-{operation_id}-"
    if all(
        any(name.startswith(prefix) for name in partition.files)
        for partition in candidates
    ):
        return {"already_applied": True}

    folder = _table_folder(metadata, spec, table)
    staging = folder / ".reorder-staging" / operation_id
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    compression = normalize_parquet_compression(parquet_compression)
    connection = duckdb.connect(":memory:")
    configure_duckdb_connection(
        connection,
        memory_limit_mb=memory_limit_mb,
        threads=threads,
        temp_directory=temp_directory,
    )
    replacements: list[dict] = []
    total_rows = 0
    try:
        with watch_cancellation(connection, cancel_event):
            connection.execute("SET preserve_insertion_order=false")
            for index, partition in enumerate(candidates):
                partition_folder = folder / (
                    partition.directory or f"partitions/{partition.name}"
                )
                expected = list(partition.files)
                new_name = f"reorder-{operation_id}-{index:04d}.parquet"
                staged_path = staging / new_name
                rows = _write_sorted_parquet(
                    connection,
                    [partition_folder / name for name in expected],
                    staged_path,
                    spec.order_by,
                    parquet_compression=compression,
                )
                replacements.append(
                    {
                        "partition": partition.name,
                        "expected_files": expected,
                        "new_files": [new_name],
                        "staged_files": [
                            {"name": new_name, "path": str(staged_path)}
                        ],
                        "rows": rows,
                        "file_bytes": staged_path.stat().st_size,
                        "old_files": expected,
                    }
                )
                total_rows += rows
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        connection.close()
    if cancel_event is not None and cancel_event.is_set():
        shutil.rmtree(staging, ignore_errors=True)
        raise DmlCancelled("DML operation canceled")

    return {
        "already_applied": False,
        "rows": total_rows,
        "replacements": replacements,
        "staging": str(staging),
    }
