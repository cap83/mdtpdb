# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Physical storage and SQL conversion helpers for extended DuckDB types."""

from __future__ import annotations

import pyarrow as pa

from mdtpdb.catalog.system_types import (
    is_geometry_type,
    is_union_type,
    system_type_for_duckdb,
)

# Types that DuckDB cannot roundtrip through parquet with their logical type.
# They are stored as text and cast back by the table read rewrite.
BASE_STORAGE_TEXT_TYPES = {
    "TIME WITH TIME ZONE",
    "TIMETZ",
    "INTERVAL",
    "BIT",
    "UUID",
    "TIMESTAMP_NS",
    "HUGEINT",
    "TIMESTAMP_S",
    "TIMESTAMP_MS",
}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _upper(data_type: object) -> str:
    return str(data_type or "").strip().upper()


def storage_kind(data_type: object) -> str | None:
    """Return ``text``, ``json`` or ``native`` for a stored logical type."""

    raw = str(data_type or "").strip()
    if not raw:
        return None
    name = raw.upper()
    if name in BASE_STORAGE_TEXT_TYPES:
        return "text"
    item = system_type_for_duckdb(raw)
    if item is not None:
        return item.storage_kind
    return None


def is_text_storage(data_type: object) -> bool:
    return storage_kind(data_type) in ("text", "json")


def storage_export_expression(name: str, data_type: object) -> str | None:
    """Expression that writes the logical value to its physical text form."""

    kind = storage_kind(data_type)
    quoted = _quote(name)
    if kind == "json":
        # UNION's textual form must keep the member tag; to_json does that.
        return f"to_json({quoted})"
    if kind == "text":
        return f"CAST({quoted} AS VARCHAR)"
    return None


def read_cast_expression(name: str, data_type: object) -> str | None:
    """Expression that restores the logical type after reading parquet."""

    kind = storage_kind(data_type)
    quoted = _quote(name)
    if kind == "json":
        return f"CAST(CAST({quoted} AS JSON) AS {data_type})"
    if kind == "text":
        return f"CAST({quoted} AS {data_type})"
    return None


def result_text_expression(name: str, data_type: object) -> str:
    """Expression used when a result field is sent as text to a client."""

    quoted = _quote(name)
    if is_union_type(data_type):
        return f"to_json({quoted})"
    return f"CAST({quoted} AS VARCHAR)"


def storage_export_sql(sql: str, columns: list[dict]) -> str:
    """Wrap a query so parquet-lossy columns are exported as text."""

    replacements = []
    for column in columns:
        name = str(column.get("name") or "")
        expression = storage_export_expression(
            name, column.get("data_type")
        )
        if expression is None:
            continue
        replacements.append(f"{expression} AS {_quote(name)}")
    if not replacements:
        return sql
    base = sql.strip()
    if base.endswith(";"):
        base = base[:-1].rstrip()
    return (
        f"SELECT * REPLACE ({', '.join(replacements)}) "
        f"FROM ({base}) AS __mdtpdb_storage"
    )


def _ingest_expression(source: str, source_type, target: str) -> str:
    """Convert one Arrow input expression to the target storage type."""

    kind = storage_kind(target)
    if kind is None and not is_geometry_type(target):
        return source
    if is_union_type(target):
        if pa.types.is_union(source_type):
            logical = f"CAST({source} AS {target})"
        else:
            logical = f"CAST(CAST({source} AS JSON) AS {target})"
        return f"to_json({logical})"
    if is_geometry_type(target):
        if storage_kind(target) == "text":
            return f"CAST(CAST({source} AS {target}) AS VARCHAR)"
        return f"CAST({source} AS {target})"
    if kind == "json":
        return f"to_json(CAST(CAST({source} AS JSON) AS {target}))"
    if kind == "text":
        return f"CAST(CAST({source} AS {target}) AS VARCHAR)"
    return source


def prepare_type_input(data, column_types):
    """Convert an Arrow table/batch to target physical types before parquet.

    ``column_types`` is an ordered list of logical DuckDB types for the
    target table.  The function returns the original object when there is
    nothing to convert, otherwise an Arrow table with the same column names.
    """

    if not column_types:
        return data
    if len(column_types) != data.num_columns:
        raise ValueError(
            "target column count does not match the Arrow input schema"
        )
    is_batch = isinstance(data, pa.RecordBatch)
    table = pa.Table.from_batches([data]) if is_batch else data
    expressions = []
    converted = False
    for index, target in enumerate(column_types):
        field = table.schema.field(index)
        source = _quote(field.name)
        expression = _ingest_expression(source, field.type, str(target))
        if expression != source:
            converted = True
        expressions.append(
            f"{expression} AS {_quote(field.name)}"
        )
    if not converted:
        return data
    import duckdb

    connection = duckdb.connect(":memory:")
    try:
        connection.register("__mdtpdb_type_input", table)
        result = connection.execute(
            "SELECT " + ", ".join(expressions)
            + " FROM __mdtpdb_type_input"
        ).fetch_arrow_table()
    finally:
        connection.close()
    if not is_batch:
        return result
    batches = result.to_batches()
    if batches:
        return batches[0]
    return pa.RecordBatch.from_arrays(
        [pa.array([], type=field.type) for field in result.schema],
        schema=result.schema,
    )
