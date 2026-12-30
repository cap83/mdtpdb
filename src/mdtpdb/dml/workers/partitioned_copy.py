# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""DuckDB-backed staging for partitioned INSERTs.

The worker materializes the INSERT rows once, routes them with a SQL CASE over
catalog partition metadata and lets DuckDB write one Hive-partitioned staging
tree.  The catalog commit then moves the staged files into the partition
folders and updates the manifests.
"""

from __future__ import annotations

import os
from pathlib import Path

from mdtpdb.catalog.partitioning import (
    DATE_TYPES,
    TIMESTAMP_TYPES,
    canonical_value,
    partition_plan,
    type_name,
)
from mdtpdb.sql.text import quote_identifier, quote_string_literal
from mdtpdb.storage.files.store import fsync_directory, fsync_file
from mdtpdb.storage.ingestion.duckdb_copy import copy_query_to_partitioned_staging
from mdtpdb.storage.ingestion.partitioned_staging import partition_key_info


def _typed_literal(value, data_type: str) -> str:
    if value is None:
        return "NULL"
    return (
        f"CAST({quote_string_literal(str(value))} "
        f"AS {data_type})"
    )


def _range_condition(
    key_sql: str,
    lower,
    upper,
    data_type: str,
) -> str:
    parts = []
    if lower is not None:
        parts.append(f"{key_sql} >= {_typed_literal(lower, data_type)}")
    if upper is not None:
        parts.append(f"{key_sql} < {_typed_literal(upper, data_type)}")
    return "(" + " AND ".join(parts) + ")" if parts else "TRUE"


def _condition_for_partition(key_sql: str, partition, strategy: str, data_type: str) -> str:
    if strategy == "list":
        values = list(partition.values or [])
        if not values:
            return "FALSE"
        items = ", ".join(_typed_literal(value, data_type) for value in values)
        return f"({key_sql} IN ({items}))"
    return _range_condition(
        key_sql, partition.lower, partition.upper, data_type
    )


def _case_sql(key_sql: str, routes: list[dict]) -> str:
    branches = " ".join(
        f"WHEN {route['condition']} THEN {route['index']}"
        for route in routes
    )
    if not branches:
        return "CAST(NULL AS INTEGER)"
    return f"CAST(CASE {branches} ELSE NULL END AS INTEGER)"


def _move_partitioned_files(
    staging_dir: Path,
    hidden_column: str,
    routes: list[dict],
    counts: dict[int, int],
    *,
    operation_id: str,
) -> tuple[list[dict], int]:
    groups = []
    total_bytes = 0
    for route in routes:
        index = int(route["index"])
        rows = int(counts.get(index, 0))
        if rows == 0:
            continue
        folder = staging_dir / f"{hidden_column}={index}"
        files = sorted(folder.rglob("*.parquet"))
        if not files:
            raise RuntimeError(
                f"partitioned COPY produced no files for partition "
                f"'{route['name']}'"
            )
        staged_files = []
        for file_index, source in enumerate(files):
            if file_index == 0:
                name = (
                    f"ingest-{operation_id}-{route['name']}.parquet"
                )
            else:
                name = (
                    f"ingest-{operation_id}-{route['name']}-"
                    f"{file_index}.parquet"
                )
            target = staging_dir / name
            os.replace(source, target)
            fsync_file(target)
            size = target.stat().st_size
            total_bytes += size
            staged_files.append({"name": name, "path": str(target)})
        groups.append(
            {
                "partition": route["name"],
                "key": route["key"],
                "staged_files": staged_files,
                "rows": rows,
            }
        )
    fsync_directory(staging_dir)
    return groups, total_bytes


def copy_partitioned_insert(
    connection,
    table,
    base_sql: str,
    staging_dir: Path | str,
    *,
    operation_id: str,
    parquet_compression: str,
) -> dict:
    """Route rows to catalog partitions and COPY them into staging.

    ``base_sql`` must expose the target columns and be safe to wrap in a
    subquery.  Routing and auto-creation use the same catalog metadata and
    boundary rules as the Arrow-based path.
    """
    _key_index, key_name, data_type = partition_key_info(table)
    key_sql = quote_identifier(key_name)
    strategy = table.partition_strategy
    staging = Path(staging_dir)
    staging.mkdir(parents=True, exist_ok=True)
    hidden = "__mdp_partition_index"
    existing_names = {column.name.lower() for column in table.columns}
    while hidden.lower() in existing_names:
        hidden += "_"

    routes: list[dict] = []
    for partition in table.partitions:
        if getattr(partition, "state", "active") != "active":
            continue
        routes.append(
            {
                "name": partition.name,
                "key": None,
                "condition": _condition_for_partition(
                    key_sql, partition, strategy, data_type
                ),
            }
        )

    base_from = f"({base_sql}) AS __mdp_insert_base"
    existing_predicate = " OR ".join(
        f"({route['condition']})" for route in routes
    ) or "FALSE"

    null_total = connection.execute(
        f"SELECT count(*) FROM {base_from} "
        f"WHERE {key_sql} IS NULL"
    ).fetchone()[0]
    if int(null_total or 0):
        raise ValueError(
            f"partition key '{key_name}' cannot be NULL"
        )

    missing = connection.execute(
        f"SELECT count(*), min({key_sql}), max({key_sql}) "
        f"FROM {base_from} "
        f"WHERE {key_sql} IS NOT NULL "
        f"AND NOT ({existing_predicate})"
    ).fetchone()
    missing_count = int(missing[0] or 0)
    if missing_count:
        auto = (
            strategy == "range"
            and bool(table.partition_interval)
            and type_name(data_type) in DATE_TYPES | TIMESTAMP_TYPES
        )
        if not auto:
            value = connection.execute(
                f"SELECT {key_sql} FROM {base_from} "
                f"WHERE {key_sql} IS NOT NULL "
                f"AND NOT ({existing_predicate}) LIMIT 1"
            ).fetchone()[0]
            raise ValueError(
                f"no partition for {key_name}="
                f"{canonical_value(value, data_type)}"
            )
        entries = partition_plan(
            missing[1],
            missing[2],
            data_type,
            table.partition_interval,
        )
        for entry in entries:
            existing = next(
                (
                    item
                    for item in table.partitions
                    if item.name.lower() == entry["name"].lower()
                ),
                None,
            )
            if existing is not None:
                if getattr(existing, "state", "active") != "active":
                    raise ValueError(
                        f"partition '{existing.name}' is not active"
                    )
                continue
            routes.append(
                {
                    "name": entry["name"],
                    "key": str(entry["lower"]),
                    "condition": _range_condition(
                        key_sql,
                        entry["lower"],
                        entry["upper"],
                        data_type,
                    ),
                }
            )

    for index, route in enumerate(routes):
        route["index"] = index

    case_sql = _case_sql(key_sql, routes)
    unmatched = connection.execute(
        f"SELECT {key_sql} FROM {base_from} "
        f"WHERE ({case_sql}) IS NULL LIMIT 1"
    ).fetchone()
    if unmatched is not None:
        raise ValueError(
            f"no partition for {key_name}="
            f"{canonical_value(unmatched[0], data_type)}"
        )

    row_counts = {
        int(index): int(rows)
        for index, rows in connection.execute(
            f"SELECT {case_sql} AS index, count(*) "
            f"FROM {base_from} GROUP BY 1"
        ).fetchall()
    }
    if not row_counts:
        return {"groups": [], "bytes": 0}

    copy_sql = (
        f"SELECT *, {case_sql} AS {quote_identifier(hidden)} "
        f"FROM {base_from}"
    )
    copy_query_to_partitioned_staging(
        connection,
        copy_sql,
        staging,
        hidden,
        compression=parquet_compression,
    )
    groups, total_bytes = _move_partitioned_files(
        staging,
        hidden,
        routes,
        row_counts,
        operation_id=str(operation_id),
    )
    return {"groups": groups, "bytes": total_bytes}
