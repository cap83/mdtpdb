# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Atomic DuckDB COPY writers for managed ingestion paths.

DuckDB writes the parquet file directly, avoiding a DuckDB -> Arrow -> PyArrow
roundtrip.  Single-file output is written next to its destination and promoted
atomically; partitioned output is written into a caller-owned staging folder
and promoted by the catalog commit.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

from mdtpdb.sql.text import quote_identifier, quote_string_literal
from mdtpdb.storage.files.store import fsync_directory, fsync_file
from mdtpdb.storage.parquet import duckdb_compression


def copy_query_to_parquet(
    connection,
    query_sql: str,
    target_path: Path | str,
    *,
    compression: str,
) -> int:
    """Write a query result directly to parquet with atomic promotion."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        result = connection.execute(
            f"COPY ({query_sql}) TO "
            f"{quote_string_literal(str(temporary).replace('\\', '/'))} "
            "(FORMAT PARQUET, "
            f"COMPRESSION {duckdb_compression(compression)})"
        ).fetchone()
        fsync_file(temporary)
        os.replace(temporary, target)
        fsync_directory(target.parent)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return int(result[0]) if result else 0


def copy_query_to_partitioned_staging(
    connection,
    query_sql: str,
    staging_dir: Path | str,
    partition_column: str,
    *,
    compression: str,
) -> Path:
    """Write a Hive-partitioned COPY into an existing staging directory.

    ``WRITE_PARTITION_COLUMNS false`` keeps the generated partition column out
    of the parquet files, so the files have the target-table schema exactly.
    """
    directory = Path(staging_dir)
    directory.mkdir(parents=True, exist_ok=True)
    connection.execute(
        f"COPY ({query_sql}) TO "
        f"{quote_string_literal(str(directory).replace('\\', '/'))} "
        "(FORMAT PARQUET, "
        f"PARTITION_BY ({quote_identifier(partition_column)}), "
        "WRITE_PARTITION_COLUMNS false, "
        f"COMPRESSION {duckdb_compression(compression)})"
    )
    return directory
