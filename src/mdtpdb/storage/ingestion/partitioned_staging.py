# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Shared partition routing and staging for data workers."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
    pyarrow_compression,
)
from mdtpdb.catalog.partitioning import (
    DATE_TYPES,
    TIMESTAMP_TYPES,
    canonical_value,
    find_partition,
    partition_plan,
    type_name,
)
from mdtpdb.sql.text import lookup_name
from mdtpdb.storage.files.store import fsync_directory, fsync_file


def table_from_snapshot(metadata, database: str, schema: str, table: str):
    db = lookup_name(metadata.databases, database)
    schema_obj = lookup_name(db.schemas, schema) if db is not None else None
    found = (
        lookup_name(schema_obj.tables, table)
        if schema_obj is not None
        else None
    )
    if found is None:
        raise ValueError(
            f"table '{database}.{schema}.{table}' does not exist"
        )
    return found


def partition_for_value(table, data_type: str, value, cache: dict):
    canonical = canonical_value(value, data_type)
    if canonical in cache:
        return cache[canonical]
    if value is None:
        raise ValueError(
            f"partition key '{table.partition_column}' cannot be NULL"
        )
    partition = find_partition(
        table.partitions,
        table.partition_strategy,
        data_type,
        value,
    )
    if partition is not None:
        result = (partition.name, None)
    else:
        if (
            table.partition_strategy != "range"
            or not table.partition_interval
            or type_name(data_type) not in DATE_TYPES | TIMESTAMP_TYPES
        ):
            raise ValueError(
                f"no partition for {table.partition_column}={canonical}"
            )
        entries = partition_plan(
            value,
            value,
            data_type,
            table.partition_interval,
            max_partitions=1,
        )
        if not entries:
            raise ValueError(
                f"no partition for {table.partition_column}={canonical}"
            )
        entry = entries[0]
        existing = next(
            (
                item
                for item in table.partitions
                if item.name.lower() == entry["name"].lower()
            ),
            None,
        )
        if existing is not None:
            if existing.state != "active":
                raise ValueError(
                    f"partition '{existing.name}' is not active"
                )
            result = (existing.name, None)
        else:
            result = (entry["name"], canonical)
    cache[canonical] = result
    return result


def partition_key_info(table) -> tuple[int, str, str]:
    """Return (column index, name, DuckDB type) of a partition key."""
    if not table.partition_strategy:
        raise ValueError(f"table '{table.name}' is not partitioned")
    key_name = table.partition_column or ""
    key_index = next(
        (
            index
            for index, column in enumerate(table.columns)
            if column.name.lower() == key_name.lower()
        ),
        None,
    )
    if key_index is None:
        raise ValueError(
            f"partition column '{key_name}' does not exist"
        )
    return (
        key_index,
        key_name,
        str(table.columns[key_index].data_type),
    )


def begin_partitioned_staging(
    metadata,
    *,
    database: str,
    schema: str,
    table: str,
    staging_dir,
    operation_id: str,
    parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
) -> dict:
    compression = normalize_parquet_compression(parquet_compression)
    found = table_from_snapshot(metadata, database, schema, table)
    if not found.partition_strategy:
        raise ValueError(f"table '{schema}.{table}' is not partitioned")
    key_index, key_name, data_type = partition_key_info(found)
    directory = Path(str(staging_dir))
    directory.mkdir(parents=True, exist_ok=True)
    return {
        "mode": "partitioned",
        "table": found,
        "data_type": data_type,
        "key_index": key_index,
        "key_name": key_name,
        "staging_dir": directory,
        "operation_id": str(operation_id or uuid4().hex[:12]),
        "parquet_compression": compression,
        "writers": {},
        "cache": {},
        "rows": 0,
        "bytes": 0,
    }


def write_partitioned_batch(state: dict, batch: pa.RecordBatch) -> None:
    table = state["table"]
    values = batch.column(state["key_index"]).to_pylist()
    grouped: dict[str, list[int]] = {}
    keys: dict[str, str | None] = {}
    for index, value in enumerate(values):
        name, key = partition_for_value(
            table,
            state["data_type"],
            value,
            state["cache"],
        )
        grouped.setdefault(name, []).append(index)
        keys[name] = key
    for partition_name, indices in grouped.items():
        info = state["writers"].get(partition_name)
        if info is None:
            file_name = (
                f"ingest-{state['operation_id']}-{partition_name}.parquet"
            )
            file_path = state["staging_dir"] / file_name
            info = {
                "writer": pq.ParquetWriter(
                    file_path,
                    batch.schema,
                    compression=pyarrow_compression(
                        state["parquet_compression"]
                    ),
                ),
                "file_name": file_name,
                "file_path": file_path,
                "rows": 0,
                "key": keys[partition_name],
            }
            state["writers"][partition_name] = info
        subset = batch if len(indices) == batch.num_rows else batch.take(
            pa.array(indices, type=pa.int64())
        )
        info["writer"].write_batch(subset)
        info["rows"] += int(subset.num_rows)
        state["rows"] += int(subset.num_rows)
    state["bytes"] += int(batch.nbytes)


def finish_partitioned_staging(state: dict) -> dict:
    groups = []
    total_bytes = 0
    for partition_name, info in state["writers"].items():
        info["writer"].close()
        info["writer"] = None
        fsync_file(info["file_path"])
        total_bytes += info["file_path"].stat().st_size
        groups.append(
            {
                "partition": partition_name,
                "key": info["key"],
                "staged_files": [
                    {
                        "name": info["file_name"],
                        "path": str(info["file_path"]),
                    }
                ],
                "rows": info["rows"],
            }
        )
    fsync_directory(state["staging_dir"])
    return {
        "groups": groups,
        "rows": state["rows"],
        "bytes": total_bytes or state["bytes"],
    }


def close_partitioned_staging(state: dict) -> None:
    for info in state.get("writers", {}).values():
        writer = info.get("writer")
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
        try:
            Path(info["file_path"]).unlink(missing_ok=True)
        except Exception:
            pass
