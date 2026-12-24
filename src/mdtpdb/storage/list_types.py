# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Validation helpers for managed LIST/ARRAY target columns.

Arrow can carry list strings but not every nested DuckDB type annotation
(UUID[], JSON[], multidimensional arrays). MDTPDB stores the logical type in
the catalog and casts Parquet reads back to it. Ingest validation still has to
happen before the file is written, so invalid element values do not become a
later read error.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

import duckdb
import pyarrow as pa

_ARRAY_TYPE_RE = re.compile(r"\[\s*\d*\s*\]\s*$")


def is_list_data_type(data_type: object) -> bool:
    """Return whether a catalog/SQL type name is a list type."""
    return bool(_ARRAY_TYPE_RE.search(str(data_type or "").strip()))


def list_column_types(columns: Iterable | None) -> dict[str, str]:
    """Map lowercase list-column names to their catalog DuckDB type."""
    result: dict[str, str] = {}
    for column in columns or []:
        if isinstance(column, dict):
            name = column.get("name")
            data_type = column.get("data_type")
        else:
            name = getattr(column, "name", None)
            data_type = getattr(column, "data_type", None)
        if name is not None and is_list_data_type(data_type):
            result[str(name).lower()] = str(data_type)
    return result


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def validate_list_columns(
    data,
    columns: Iterable | dict[str, str] | None,
    *,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> None:
    """Raise ValueError if list values cannot be cast to the target type.

    The physical Arrow/parquet representation is intentionally left unchanged:
    the catalog type plus the read cast remains authoritative. DuckDB evaluates
    the cast, including element validation for UUID[], JSON[] and nested lists.
    """
    if isinstance(columns, dict):
        target_types = {
            str(name).lower(): str(data_type)
            for name, data_type in columns.items()
        }
    else:
        target_types = list_column_types(columns)

    names = [
        field.name
        for field in data.schema
        if field.name.lower() in target_types
    ]
    if not names or data.num_rows == 0:
        return

    own_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        connection.register("__mdtpdb_list_input", data)
        expressions = ", ".join(
            f"CAST({_quote_identifier(name)} AS "
            f"{target_types[name.lower()]}) AS {_quote_identifier(name)}"
            for name in names
        )
        try:
            connection.execute(
                "CREATE OR REPLACE TEMP TABLE __mdtpdb_list_validated AS "
                f"SELECT {expressions} FROM __mdtpdb_list_input"
            )
            connection.execute("DROP TABLE __mdtpdb_list_validated")
        except Exception as exc:
            raise ValueError(
                "invalid values for list column(s): " + ", ".join(names)
            ) from exc
    finally:
        if own_connection:
            connection.close()
