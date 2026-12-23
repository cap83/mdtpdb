# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Node-level table file inventory, sampling and part export helpers.

This is the internal ansodp-facing API: a part is one parquet file, and the
catalog remains the source of truth for which files belong to a table.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.catalog.metadata.model import Metadata, TableMetadata
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.sql.text import lookup_name
from mdtpdb.storage.files.s3 import is_s3_uri


NODE_TABLE_FILES_SCHEMA = pa.schema(
    [
        ("database", pa.string()),
        ("schema", pa.string()),
        ("table", pa.string()),
        ("partition", pa.string()),
        ("file", pa.string()),
        ("path", pa.string()),
        ("size_bytes", pa.int64()),
        ("rows", pa.int64()),
        ("row_groups", pa.int64()),
        ("exists", pa.bool_()),
    ]
)

NODE_TABLE_STATS_SCHEMA = pa.schema(
    [
        ("database", pa.string()),
        ("schema", pa.string()),
        ("table", pa.string()),
        ("file", pa.string()),
        ("column", pa.string()),
        ("data_type", pa.string()),
        ("rows", pa.int64()),
        ("sampled_rows", pa.int64()),
        ("null_count", pa.int64()),
        ("distinct_count", pa.int64()),
        ("top_values", pa.string()),
        ("full", pa.bool_()),
    ]
)


def resolve_table(
    metadata: Metadata,
    database: str | None,
    schema: str | None,
    table: str | None,
):
    if not database:
        raise RewriteError("database is required", "3D000")
    if not schema:
        raise RewriteError("schema is required", "3F000")
    if not table:
        raise RewriteError("table is required", "42P01")

    db = lookup_name(metadata.databases, database)
    if db is None:
        raise RewriteError(
            f"database '{database}' does not exist",
            "3D000",
        )
    sch = lookup_name(db.schemas, schema)
    if sch is None:
        raise RewriteError(
            f"schema '{schema}' does not exist in database '{database}'",
            "3F000",
        )
    tbl = lookup_name(sch.tables, table)
    if tbl is None:
        raise RewriteError(
            f"table '{database}.{schema}.{table}' does not exist",
            "42P01",
        )
    return db, sch, tbl


def _table_folder(database, schema, table: TableMetadata) -> Path:
    location = table.location or (
        Path(database.location) / schema.name / table.name
    )
    folder = Path(location)
    if is_s3_uri(str(folder)):
        raise RewriteError(
            "node file API supports local tables only",
            "0A000",
        )
    return folder


def _file_entries(database, schema, table: TableMetadata):
    """Yield (partition_name, relative name, absolute path)."""
    folder = _table_folder(database, schema, table)
    if table.partition_strategy:
        for partition in table.partitions:
            if getattr(partition, "state", "active") != "active":
                continue
            relative_dir = partition.directory or f"partitions/{partition.name}"
            partition_folder = folder / relative_dir
            for name in sorted(partition.files or []):
                yield partition.name, f"{relative_dir}/{name}", partition_folder / name
        return

    if table.files:
        for name in sorted(table.files):
            yield None, name, folder / name
        return

    if folder.is_dir():
        for path in sorted(folder.glob("*.parquet")):
            yield None, path.name, path


def _parquet_info(path: Path) -> dict:
    if not path.is_file():
        return {
            "exists": False,
            "size_bytes": 0,
            "rows": 0,
            "row_groups": 0,
        }
    metadata = pq.ParquetFile(path).metadata
    return {
        "exists": True,
        "size_bytes": path.stat().st_size,
        "rows": int(metadata.num_rows),
        "row_groups": int(metadata.num_row_groups),
    }


def list_table_files(
    metadata: Metadata,
    *,
    database: str,
    schema: str,
    table: str,
    partition: str | None = None,
) -> list[dict]:
    db, sch, tbl = resolve_table(metadata, database, schema, table)
    rows = []
    for partition_name, relative, path in _file_entries(db, sch, tbl):
        if partition and (partition_name or "").lower() != partition.lower():
            continue
        info = _parquet_info(path)
        rows.append(
            {
                "database": db.name,
                "schema": sch.name,
                "table": tbl.name,
                "partition": partition_name,
                "file": relative,
                "path": str(path.resolve()),
                "size_bytes": info["size_bytes"],
                "rows": info["rows"],
                "row_groups": info["row_groups"],
                "exists": info["exists"],
            }
        )
    return rows


def _resolve_file_entry(
    db,
    sch,
    tbl,
    file: str,
) -> tuple[str | None, str, Path]:
    if not file:
        raise RewriteError("file is required", "22023")
    for partition_name, relative, path in _file_entries(db, sch, tbl):
        if relative == file:
            return partition_name, relative, path
    raise RewriteError(
        f"file '{file}' not found in table '{db.name}.{sch.name}.{tbl.name}'",
        "42704",
    )


def read_table_file(
    metadata: Metadata,
    *,
    database: str,
    schema: str,
    table: str,
    file: str,
) -> pa.Table:
    db, sch, tbl = resolve_table(metadata, database, schema, table)
    _, _, path = _resolve_file_entry(db, sch, tbl, file)
    if not path.is_file():
        raise RewriteError(
            f"file '{file}' does not exist on the server",
            "58P01",
        )
    return pq.read_table(path)


def _value_text(value) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def get_table_stats(
    metadata: Metadata,
    *,
    database: str,
    schema: str,
    table: str,
    file: str | None = None,
    columns: list[str] | None = None,
    sample_rows: int | None = None,
    top_k: int | None = None,
) -> list[dict]:
    db, sch, tbl = resolve_table(metadata, database, schema, table)
    entries = list(_file_entries(db, sch, tbl))
    if file:
        entries = [
            entry
            for entry in entries
            if entry[1] == file
        ]
        if not entries:
            raise RewriteError(
                f"file '{file}' not found in table "
                f"'{db.name}.{sch.name}.{tbl.name}'",
                "42704",
            )

    column_names = list(columns or [])
    if not column_names:
        column_names = [column.name for column in tbl.columns]
    known = {column.name: column for column in tbl.columns}
    missing = [name for name in column_names if name not in known]
    if missing:
        raise RewriteError(
            "unknown column(s): " + ", ".join(missing),
            "42703",
        )

    if sample_rows is None:
        sample_rows = 100_000
    if sample_rows < 0:
        raise RewriteError("sample_rows must be >= 0", "22023")
    if top_k is None or top_k <= 0:
        top_k = 10

    total_rows = sum(_parquet_info(path)["rows"] for _, _, path in entries)
    full = bool(sample_rows == 0)
    limit = None if sample_rows == 0 else sample_rows
    counters = {name: Counter() for name in column_names}
    null_counts = {name: 0 for name in column_names}
    sampled = 0

    for _, _, path in entries:
        if not path.is_file():
            continue
        if limit is not None and sampled >= limit:
            break
        parquet = pq.ParquetFile(path)
        remaining = None if limit is None else limit - sampled
        batch_size = 65_536 if remaining is None else min(65_536, remaining)
        for batch in parquet.iter_batches(
            columns=column_names,
            batch_size=max(1, batch_size),
        ):
            if remaining is not None and batch.num_rows > remaining:
                batch = batch.slice(0, remaining)
            if batch.num_rows == 0:
                break
            data = batch.to_pydict()
            for name in column_names:
                for value in data[name]:
                    if value is None:
                        null_counts[name] += 1
                    else:
                        counters[name][_value_text(value)] += 1
            sampled += batch.num_rows
            if limit is not None and sampled >= limit:
                break
            if remaining is not None:
                remaining = max(0, limit - sampled)
                if remaining == 0:
                    break
                batch_size = min(65_536, remaining)
            if limit is not None and sampled >= limit:
                break
        if limit is not None and sampled >= limit:
            break
    if total_rows == 0:
        full = True
    elif limit is not None and sampled >= total_rows:
        full = True

    rows = []
    for name in column_names:
        top = [
            {"value": value, "count": int(count)}
            for value, count in counters[name].most_common(top_k)
        ]
        rows.append(
            {
                "database": db.name,
                "schema": sch.name,
                "table": tbl.name,
                "file": file or None,
                "column": name,
                "data_type": known[name].data_type,
                "rows": int(total_rows),
                "sampled_rows": int(sampled),
                "null_count": int(null_counts[name]),
                "distinct_count": int(len(counters[name])),
                "top_values": json.dumps(
                    top,
                    ensure_ascii=False,
                ),
                "full": bool(full),
            }
        )
    return rows
