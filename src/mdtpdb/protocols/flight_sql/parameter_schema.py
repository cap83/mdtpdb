# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Infer Arrow parameter schemas for prepared Flight SQL statements.

Flight SQL JDBC clients (including DBeaver) size their PreparedStatement
parameter list from the parameter_schema returned by CreatePreparedStatement.
Without it, the client has zero parameters and setObject(1, ...) fails with
"parameter ordinal 1 out of range".

The server binds parameters itself (values are rendered into SQL), so the
schema only needs to tell the client how many parameters there are and what
Arrow types to send.  For INSERT/UPDATE we use catalog column types when
possible; unknown contexts fall back to VARCHAR.
"""

from __future__ import annotations

from collections.abc import Iterable

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.text import lookup_name


def _placeholder_position(placeholder: exp.Placeholder) -> int | None:
    token = placeholder.this
    if token is None:
        return None
    try:
        return int(str(token)) - 1
    except (TypeError, ValueError):
        return None


def _placeholder_order(expression: exp.Expression) -> list[tuple[exp.Placeholder, int]] | None:
    order: list[tuple[exp.Placeholder, int]] = []
    positional = 0
    for placeholder in expression.find_all(exp.Placeholder):
        if placeholder.this is None:
            index = positional
            positional += 1
        else:
            index = _placeholder_position(placeholder)
            if index is None or index < 0:
                return None
        order.append((placeholder, index))
    return order


def _resolve_table(
    table: exp.Expression | None,
    metadata,
    database: str | None,
    schema: str | None,
):
    if not isinstance(table, exp.Table):
        return None
    database_name = str(table.catalog or database or "")
    schema_name = str(table.db or schema or "public")
    table_name = str(table.name or "")
    if not database_name or not table_name:
        return None
    db_obj = lookup_name(metadata.databases, database_name)
    if db_obj is None:
        return None
    schema_obj = lookup_name(db_obj.schemas, schema_name)
    if schema_obj is None:
        return None
    return lookup_name(schema_obj.tables, table_name)


def _column_type(table, name: str) -> str | None:
    for column in getattr(table, "columns", []) or []:
        if column.name.lower() == name.lower():
            return column.data_type
    return None


def _infer_cast_type(placeholder: exp.Placeholder) -> str | None:
    node = placeholder.parent
    while node is not None:
        if isinstance(node, exp.Cast):
            try:
                return node.to.sql(dialect=MdtpDuckDB)
            except Exception:
                return None
        node = node.parent
    return None


def _infer_equalities(
    expression: exp.Expression,
    types: list[str | None],
    order: list[tuple[exp.Placeholder, int]],
    table,
) -> None:
    if table is None:
        return
    mapping = {id(placeholder): index for placeholder, index in order}
    for equality in expression.find_all(exp.EQ):
        left = equality.this
        right = equality.expression
        column = None
        if isinstance(right, exp.Column) and left is not None:
            if left.find(exp.Placeholder) is not None:
                column = right
        if isinstance(left, exp.Column) and right is not None:
            if right.find(exp.Placeholder) is not None:
                column = left
        if column is None:
            continue
        type_name = _column_type(table, column.name)
        for placeholder in equality.find_all(exp.Placeholder):
            index = mapping.get(id(placeholder))
            if index is not None and types[index] is None:
                types[index] = type_name


def _infer_insert(
    expression: exp.Expression,
    types: list[str | None],
    order: list[tuple[exp.Placeholder, int]],
    metadata,
    database: str | None,
    schema: str | None,
) -> None:
    if not isinstance(expression, exp.Insert):
        return
    target = expression.this
    target_columns = []
    if isinstance(target, exp.Schema):
        table_node = target.this
        target_columns = list(target.expressions)
    else:
        table_node = target
    table = _resolve_table(table_node, metadata, database, schema)
    if table is None:
        return
    catalog_columns = sorted(
        getattr(table, "columns", []) or [],
        key=lambda column: getattr(column, "ordinal", 0),
    )
    if target_columns:
        by_name = {column.name.lower(): column for column in catalog_columns}
        mapped_columns = [
            by_name.get(str(column.name).lower()) for column in target_columns
        ]
    else:
        mapped_columns = catalog_columns

    mapping = {id(placeholder): index for placeholder, index in order}
    values = expression.expression
    if isinstance(values, exp.Values):
        for row in values.expressions:
            if not isinstance(row, exp.Tuple):
                continue
            for position, item in enumerate(row.expressions):
                if position >= len(mapped_columns):
                    continue
                column = mapped_columns[position]
                type_name = getattr(column, "data_type", None)
                for placeholder in item.find_all(exp.Placeholder):
                    index = mapping.get(id(placeholder))
                    if index is not None and type_name:
                        types[index] = type_name
    elif isinstance(values, exp.Select):
        for position, item in enumerate(values.expressions):
            if position >= len(mapped_columns):
                continue
            column = mapped_columns[position]
            type_name = getattr(column, "data_type", None)
            for placeholder in item.find_all(exp.Placeholder):
                index = mapping.get(id(placeholder))
                if index is not None and type_name:
                    types[index] = type_name


def _infer_update(
    expression: exp.Expression,
    types: list[str | None],
    order: list[tuple[exp.Placeholder, int]],
    metadata,
    database: str | None,
    schema: str | None,
) -> None:
    if not isinstance(expression, exp.Update):
        return
    table = _resolve_table(expression.this, metadata, database, schema)
    _infer_equalities(expression, types, order, table)


def _infer_select(
    expression: exp.Expression,
    types: list[str | None],
    order: list[tuple[exp.Placeholder, int]],
    metadata,
    database: str | None,
    schema: str | None,
) -> None:
    if not isinstance(expression, exp.Select):
        return
    table = _resolve_table(expression.find(exp.Table), metadata, database, schema)
    _infer_equalities(expression, types, order, table)


def _arrow_schema(types: Iterable[str | None]) -> pa.Schema:
    """Turn catalog type names into an Arrow schema using DuckDB's mapping."""
    fields: list[pa.Field] = []
    connection = duckdb.connect(":memory:")
    try:
        for index, type_name in enumerate(types):
            name = str(index)
            type_sql = type_name or "VARCHAR"
            try:
                schema = connection.sql(
                    f"SELECT CAST(NULL AS {type_sql}) AS value LIMIT 0"
                ).to_arrow_table().schema
                arrow_type = schema.field("value").type
            except Exception:
                arrow_type = pa.string()
            fields.append(pa.field(name, arrow_type, nullable=True))
    finally:
        connection.close()
    return pa.schema(fields)


def parameter_schema_bytes(
    sql: str,
    metadata,
    database: str | None = None,
    schema: str | None = None,
) -> bytes:
    """Return an IPC-encoded Arrow schema for the SQL bind parameters.

    Empty bytes are returned when the statement has no positional parameters
    or cannot be parsed.  A parsed statement with placeholders always gets a
    parameter schema, even if some/ all types have to fall back to VARCHAR.
    """
    if not sql or not sql.strip():
        return b""
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return b""
    order = _placeholder_order(expression)
    if not order:
        return b""

    count = max(index for _, index in order) + 1
    types: list[str | None] = [None] * count

    _infer_insert(expression, types, order, metadata, database, schema)
    _infer_update(expression, types, order, metadata, database, schema)
    _infer_select(expression, types, order, metadata, database, schema)

    for placeholder, index in order:
        if types[index] is None:
            types[index] = _infer_cast_type(placeholder)

    return _arrow_schema(types).serialize().to_pybytes()
