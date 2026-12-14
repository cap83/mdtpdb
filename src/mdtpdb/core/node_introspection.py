"""Catalog and parquet inventory helpers for the node API."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable

import pyarrow.parquet as pq

from mdtpdb.catalog.metadata import Metadata, TableMetadata


def _json_value(value):
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _table_folder(database, schema, table: TableMetadata) -> Path:
    return Path(
        table.location
        or (Path(database.location) / schema.name / table.name)
    )


def _table_files(database, schema, table: TableMetadata, limit: int | None = None):
    """Yield (partition_name, relative_path, absolute_path) for a table."""
    folder = _table_folder(database, schema, table)
    if table.partition_strategy:
        for partition in table.partitions:
            if getattr(partition, "state", "active") != "active":
                continue
            partition_folder = folder / (
                partition.directory or f"partitions/{partition.name}"
            )
            for name in partition.files:
                yield partition.name, f"{partition.directory or 'partitions/' + partition.name}/{name}", partition_folder / name
                if limit is not None:
                    limit -= 1
                    if limit <= 0:
                        return
        return
    if table.files:
        for name in table.files:
            yield None, name, folder / name
            if limit is not None:
                limit -= 1
                if limit <= 0:
                    return
        return
    if folder.is_dir():
        paths = sorted(folder.glob("*.parquet"))
        for path in paths:
            yield None, path.name, path
            if limit is not None:
                limit -= 1
                if limit <= 0:
                    return


def _parquet_info(path: Path) -> dict:
    if not path.is_file():
        return {"rows": 0, "bytes": 0, "row_groups": 0, "columns": {}}
    meta = pq.ParquetFile(path).metadata
    columns: dict[str, dict] = {}
    names = list(meta.schema.names)
    for column_index, name in enumerate(names):
        minimum = maximum = None
        nulls = 0
        seen_min = seen_max = False
        for group_index in range(meta.num_row_groups):
            stats = meta.row_group(group_index).column(column_index).statistics
            if stats is None:
                continue
            if stats.has_min_max:
                minimum = stats.min if not seen_min or stats.min < minimum else minimum
                maximum = stats.max if not seen_max or stats.max > maximum else maximum
                seen_min = seen_max = True
            if stats.null_count is not None:
                nulls += int(stats.null_count)
        columns[name] = {
            "min": _json_value(minimum),
            "max": _json_value(maximum),
            "null_count": nulls,
        }
    return {
        "rows": int(meta.num_rows),
        "bytes": path.stat().st_size,
        "row_groups": int(meta.num_row_groups),
        "columns": columns,
    }


def _visible(
    database,
    schema,
    table,
    allowed: Callable[..., bool] | None,
) -> bool:
    if allowed is None:
        return True
    try:
        return bool(allowed(database, schema, table))
    except Exception:
        return False


def table_parts(
    metadata: Metadata,
    *,
    database: str | None = None,
    schema: str | None = None,
    table: str | None = None,
    allowed: Callable[..., bool] | None = None,
    limit: int = 1000,
) -> list[dict]:
    result = []
    for db in metadata.databases.values():
        if database and db.name.lower() != database.lower():
            continue
        for sch in db.schemas.values():
            if schema and sch.name.lower() != schema.lower():
                continue
            for tbl in sch.tables.values():
                if table and tbl.name.lower() != table.lower():
                    continue
                if not _visible(db, sch, tbl, allowed):
                    continue
                for partition_name, relative, path in _table_files(
                    db, sch, tbl, limit=max(0, limit - len(result))
                ):
                    info = _parquet_info(path)
                    result.append(
                        {
                            "database": db.name,
                            "schema": sch.name,
                            "table": tbl.name,
                            "partition": partition_name,
                            "path": relative,
                            "absolute_path": str(path),
                            "rows": info["rows"],
                            "bytes": info["bytes"],
                            "row_groups": info["row_groups"],
                            "columns": info["columns"],
                        }
                    )
                    if len(result) >= limit:
                        return result
    return result


def list_tables(
    metadata: Metadata,
    *,
    database: str | None = None,
    schema: str | None = None,
    allowed: Callable[..., bool] | None = None,
) -> list[dict]:
    result = []
    for db in metadata.databases.values():
        if database and db.name.lower() != database.lower():
            continue
        for sch in db.schemas.values():
            if schema and sch.name.lower() != schema.lower():
                continue
            for tbl in sch.tables.values():
                if not _visible(db, sch, tbl, allowed):
                    continue
                parts = table_parts(
                    metadata,
                    database=db.name,
                    schema=sch.name,
                    table=tbl.name,
                    allowed=allowed,
                    limit=10_000,
                )
                result.append(
                    {
                        "database": db.name,
                        "schema": sch.name,
                        "table": tbl.name,
                        "location": str(_table_folder(db, sch, tbl)),
                        "partitioned": bool(tbl.partition_strategy),
                        "partition_strategy": tbl.partition_strategy,
                        "partition_column": tbl.partition_column,
                        "partition_count": len(tbl.partitions) if tbl.partition_strategy else 0,
                        "file_count": len(parts),
                        "rows": sum(item["rows"] for item in parts),
                        "bytes": sum(item["bytes"] for item in parts),
                        "columns": [
                            {"name": col.name, "type": col.data_type}
                            for col in tbl.columns
                        ],
                    }
                )
    return result


def table_stats(
    metadata: Metadata,
    *,
    database: str,
    schema: str,
    table: str,
    columns: list[str] | None = None,
    sample_rows: int = 100_000,
    top_k: int = 10,
    allowed: Callable[..., bool] | None = None,
) -> dict:
    db = metadata.get_database(database)
    if db is None:
        raise KeyError(f"database '{database}' does not exist")
    sch = db.schemas.get(schema) or next(
        (item for item in db.schemas.values() if item.name.lower() == schema.lower()),
        None,
    )
    if sch is None:
        raise KeyError(f"schema '{schema}' does not exist")
    tbl = sch.tables.get(table) or next(
        (item for item in sch.tables.values() if item.name.lower() == table.lower()),
        None,
    )
    if tbl is None:
        raise KeyError(f"table '{schema}.{table}' does not exist")
    if not _visible(db, sch, tbl, allowed):
        raise PermissionError("permission denied")
    names = columns or [col.name for col in tbl.columns]
    types = {col.name: col.data_type for col in tbl.columns}
    parts = table_parts(
        metadata, database=db.name, schema=sch.name, table=tbl.name,
        allowed=allowed, limit=100_000,
    )
    counters = {name: Counter() for name in names}
    sampled = 0
    for part in parts:
        if sampled >= sample_rows:
            break
        path = Path(part["absolute_path"])
        if not path.is_file():
            continue
        parquet = pq.ParquetFile(path)
        remaining = sample_rows - sampled
        if remaining <= 0:
            break
        for batch in parquet.iter_batches(
            columns=names, batch_size=min(65_536, max(1, remaining))
        ):
            if batch.num_rows > remaining:
                batch = batch.slice(0, remaining)
            table_data = batch.to_pydict()
            rows = batch.num_rows
            for name in names:
                counters[name].update(
                    str(value) if value is not None else None
                    for value in table_data[name]
                )
            sampled += rows
            remaining = sample_rows - sampled
            if remaining <= 0:
                break
    total_rows = sum(part["rows"] for part in parts)
    column_rows = []
    for name in names:
        counter = counters[name]
        most_common = counter.most_common(top_k)
        column_rows.append(
            {
                "name": name,
                "type": types.get(name),
                "ndv_approx": len(counter),
                "top_k": [
                    {"value": value, "count": count}
                    for value, count in most_common
                ],
                "exact": total_rows <= sample_rows and sampled >= total_rows,
            }
        )
    return {
        "database": db.name,
        "schema": sch.name,
        "table": tbl.name,
        "rows": total_rows,
        "bytes": sum(part["bytes"] for part in parts),
        "file_count": len(parts),
        "sampled_rows": sampled,
        "sample_rows": sample_rows,
        "full": total_rows <= sample_rows and sampled >= total_rows,
        "columns": column_rows,
    }
