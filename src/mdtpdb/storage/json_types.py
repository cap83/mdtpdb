# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Arrow/Parquet JSON helpers for managed MDTPDB tables.

DuckDB's JSON is a logical type over UTF-8 strings, but PyArrow needs the
``arrow.json`` extension type for Parquet to carry the JSON logical annotation.
Plain Arrow strings would otherwise be stored as Parquet UTF8 and come back as
VARCHAR.  These helpers convert target JSON columns before a managed write and
optionally validate their contents with DuckDB's JSON parser.
"""

from __future__ import annotations

from collections.abc import Iterable

import duckdb
import pyarrow as pa

JSON_EXTENSION_NAME = "arrow.json"


def is_json_data_type(data_type: object) -> bool:
    """Return whether a catalog/SQL type name denotes DuckDB JSON."""
    name = str(data_type or "").strip().upper().split("(", 1)[0].strip()
    return name == "JSON"


def json_column_names(columns: Iterable | None) -> list[str]:
    """Names of JSON columns from catalog ColumnMetadata-like objects."""
    names: list[str] = []
    for column in columns or []:
        if isinstance(column, dict):
            name = column.get("name")
            data_type = column.get("data_type")
        else:
            name = getattr(column, "name", None)
            data_type = getattr(column, "data_type", None)
        if name is not None and is_json_data_type(data_type):
            names.append(str(name))
    return names


def json_schema_column_names(schema: pa.Schema | None) -> list[str]:
    """Names of Arrow fields already carrying the arrow.json extension."""
    if schema is None:
        return []
    names: list[str] = []
    for field in schema:
        if _is_json_field(field):
            names.append(field.name)
    return names


def _is_json_extension_type(data_type) -> bool:
    return (
        isinstance(data_type, pa.BaseExtensionType)
        and data_type.extension_name == JSON_EXTENSION_NAME
    )


def _is_json_field(field: pa.Field) -> bool:
    if _is_json_extension_type(field.type):
        return True
    metadata = field.metadata or {}
    value = metadata.get(b"ARROW:extension:name")
    if isinstance(value, bytes):
        return value == JSON_EXTENSION_NAME.encode("ascii")
    return value == JSON_EXTENSION_NAME


def with_json_columns(data, columns: Iterable[str] | None):
    """Convert matching Arrow string columns to the arrow.json extension type.

    The operation is idempotent for fields that are already arrow.json.  Column
    names are matched case-insensitively.  Missing names are ignored so callers
    can pass the full target table schema.
    """
    names = {str(name).lower() for name in (columns or [])}
    if not names:
        return data

    fields = []
    arrays = []
    for field, array in zip(data.schema, data.columns):
        if field.name.lower() not in names or _is_json_extension_type(field.type):
            fields.append(field)
            arrays.append(array)
            continue
        if not (pa.types.is_string(field.type) or pa.types.is_large_string(field.type)):
            raise ValueError(
                f"JSON column '{field.name}' requires Arrow string data, "
                f"got {field.type}"
            )
        fields.append(
            pa.field(
                field.name,
                pa.json_(),
                nullable=field.nullable,
                metadata=field.metadata,
            )
        )
        arrays.append(array.cast(pa.json_()))

    schema = pa.schema(fields, metadata=data.schema.metadata)
    if isinstance(data, pa.RecordBatch):
        return pa.RecordBatch.from_arrays(arrays, schema=schema)
    return pa.Table.from_arrays(arrays, schema=schema)


def validate_json_columns(
    data,
    columns: Iterable[str] | None,
    *,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> None:
    """Raise ValueError when any matching non-NULL Arrow value is invalid JSON.

    DuckDB performs the validation, so syntax and accepted value semantics match
    the MDTPDB execution engine.  The check is a no-op for zero-row inputs.
    """
    requested = {str(name).lower() for name in (columns or [])}
    names = [
        field.name
        for field in data.schema
        if field.name.lower() in requested
    ]
    if not names or data.num_rows == 0:
        return
    own_connection = connection is None
    if connection is None:
        connection = duckdb.connect(":memory:")
    try:
        connection.register("__mdtp_json_input", data)
        conditions = []
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            conditions.append(
                f"({quoted} IS NOT NULL AND "
                f"NOT json_valid(CAST({quoted} AS VARCHAR)))"
            )
        bad = connection.execute(
            "SELECT count(*) FROM __mdtp_json_input WHERE "
            + " OR ".join(conditions)
        ).fetchone()[0]
        if int(bad or 0) > 0:
            raise ValueError(
                "invalid JSON in column(s): " + ", ".join(names)
            )
    finally:
        if own_connection:
            connection.close()


def prepare_json_input(
    data,
    columns: Iterable[str] | None,
    *,
    validate: bool = False,
    connection: duckdb.DuckDBPyConnection | None = None,
):
    """Convert matching columns to arrow.json and optionally validate values."""
    result = with_json_columns(data, columns)
    if validate:
        validate_json_columns(result, columns, connection=connection)
    return result
