# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL view-definition and pg_type introspection helpers/handlers."""

from __future__ import annotations

import re

import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.sql.text import lookup_name
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.protocols.postgres.pg_arrays import (
    PG_ARRAY_TYPE_NAMES,
    array_type_for_duckdb,
)
from mdtpdb.protocols.postgres.pg_complex import (
    is_map_or_struct_array_type,
    is_map_or_struct_type,
)
from mdtpdb.catalog.pg_uint_types import (
    PG_UINT_PG_NAMES,
    PG_UINT_TYPES,
    uint_type_for_duckdb,
)
from mdtpdb.catalog.system_types import (
    SYSTEM_TYPES,
    system_type_for_duckdb,
)

_PG_TYPE_OIDS = {
    "BOOLEAN": 16,
    "TINYINT": 21,
    "SMALLINT": 21,
    "INTEGER": 23,
    "BIGINT": 20,
    "HUGEINT": 1700,
    "UTINYINT": PG_UINT_TYPES["UTINYINT"].oid,
    "USMALLINT": PG_UINT_TYPES["USMALLINT"].oid,
    "UINTEGER": PG_UINT_TYPES["UINTEGER"].oid,
    "UBIGINT": PG_UINT_TYPES["UBIGINT"].oid,
    "REAL": 700,
    "FLOAT": 700,
    "DOUBLE": 701,
    "DECIMAL": 1700,
    "NUMERIC": 1700,
    "VARCHAR": 25,
    "TEXT": 25,
    "STRING": 25,
    "BLOB": 17,
    "DATE": 1082,
    "TIME": 1083,
    "TIMESTAMP": 1114,
    "TIMESTAMPTZ": 1184,
    "INTERVAL": 1186,
    "UUID": 2950,
    "JSON": 114,
    "BIT": 1562,
}

_PG_TYPE_NAMES = {
    16: "bool",
    20: "int8",
    21: "int2",
    23: "int4",
    25: "text",
    114: "json",
    700: "float4",
    701: "float8",
    1015: "_varchar",
    1082: "date",
    1083: "time",
    1114: "timestamp",
    1184: "timestamptz",
    1186: "interval",
    1266: "timetz",
    1562: "varbit",
    1700: "numeric",
    2950: "uuid",
}
_PG_TYPE_NAMES.update(PG_ARRAY_TYPE_NAMES)
_PG_TYPE_NAMES.update(PG_UINT_PG_NAMES)
for _system_type in SYSTEM_TYPES:
    _PG_TYPE_NAMES[_system_type.oid] = _system_type.pg_name
    _PG_TYPE_NAMES[_system_type.array_oid] = "_" + _system_type.pg_name

_VIEWDEF_CALL = re.compile(
    r"^\s*select\s+(?:pg_catalog\.)?pg_get_viewdef\s*\(\s*"
    r"(?P<arg>\d+|'(?:[^']|'')*'"
    r"(?:\s*::\s*(?:regclass|text|oid|varchar))?)"
    r"(?:\s*,\s*(?:true|false))?\s*\)"
    r"(?:\s+as\s+(?P<alias>[a-z_][a-z0-9_$]*))?\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)

def _pg_type_oid(data_type: str) -> int:
    uint_info = uint_type_for_duckdb(data_type)
    if uint_info is not None:
        type_info, is_array = uint_info
        return type_info.array_oid if is_array else type_info.oid
    system_type = system_type_for_duckdb(data_type)
    if system_type is not None:
        return system_type.oid
    array_type = array_type_for_duckdb(data_type)
    if array_type is not None:
        return array_type.array_oid
    raw = (data_type or "").strip()
    if is_map_or_struct_array_type(raw):
        return 199
    if is_map_or_struct_type(raw):
        return 114
    if raw.endswith("[]"):
        return 1009
    raw_upper = raw.upper()
    if raw_upper in ("TIMETZ", "TIME WITH TIME ZONE"):
        return 1266
    if raw_upper in ("TIMESTAMPTZ", "TIMESTAMP WITH TIME ZONE"):
        return 1184
    if raw_upper in ("TIMESTAMP_S", "TIMESTAMP_MS"):
        return 1114
    name = raw_upper.split("(")[0].strip()

    for suffix in (" WITH TIME ZONE", " WITHOUT TIME ZONE"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]

    return _PG_TYPE_OIDS.get(name, 25)

def _type_info_oid(
    sql: str,
    query_args=None,
    *,
    text: str | None = None,
) -> int | None:
    """Recognize pgJDBC's pg_type TypeInfoCache query and return its OID."""
    sql = text if text is not None else sql
    lower = sql.lower()
    if "pg_catalog.pg_type" not in lower or "current_schemas" not in lower:
        return None
    if "t.oid" not in lower:
        return None
    match = re.search(r"t\.oid\s*=\s*(?:\$(\d+)|(\d+))", sql, re.IGNORECASE)
    if match is None:
        return None
    if match.group(2) is not None:
        return int(match.group(2))
    index = int(match.group(1)) - 1
    if not query_args or index >= len(query_args):
        return None
    value = query_args[index]
    if isinstance(value, int):
        return value
    if isinstance(value, bytes) and len(value) == 4:
        return int.from_bytes(value, "big")
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None

def _viewdef_call(sql: str, *, text: str | None = None):
    match = _VIEWDEF_CALL.match(text if text is not None else sql)
    if match is None:
        return None
    return match.group("arg"), match.group("alias")

def _view_column_rows(
    metadata,
    database: str,
    schema: str,
    view,
    seen: set[int] | None = None,
):
    """Infer output columns of a catalog view from its stored SELECT.

    This covers the common DBeaver introspection paths: SELECT *, table.*,
    explicit columns, aliases and joins over catalog tables/views. Expressions
    that cannot be typed without executing the query are exposed as VARCHAR
    so clients still get the correct column list.
    """
    if seen is None:
        seen = set()
    if view.oid in seen:
        return []
    seen = set(seen)
    seen.add(view.oid)

    try:
        expression = sqlglot.parse_one(view.sql, read=MdtpDuckDB)
    except Exception:
        return []
    select = expression if isinstance(expression, exp.Select) else expression.find(exp.Select)
    if select is None:
        return []

    def relation_columns(db_name: str, schema_name: str, object_name: str):
        db = lookup_name(metadata.databases, db_name) if metadata else None
        schema_obj = lookup_name(db.schemas, schema_name) if db else None
        if schema_obj is None:
            return []
        table_obj = lookup_name(schema_obj.tables, object_name)
        if table_obj is not None:
            return [
                (column.name, column.data_type, bool(column.nullable))
                for column in table_obj.columns
            ]
        view_obj = lookup_name(schema_obj.views, object_name)
        if view_obj is not None:
            return _view_column_rows(
                metadata, db.name, schema_obj.name, view_obj, seen
            )
        return []

    sources: dict[str, list[tuple[str, str, bool]]] = {}
    ordered_sources: list[list[tuple[str, str, bool]]] = []
    for table in select.find_all(exp.Table):
        parts = [
            part.name
            for part in (
                table.args.get("catalog"),
                table.args.get("db"),
                table.this,
            )
            if part is not None
        ]
        if len(parts) == 1:
            db_name, schema_name, object_name = database, schema, parts[0]
        elif len(parts) == 2:
            db_name, schema_name, object_name = database, parts[0], parts[1]
        elif len(parts) == 3:
            db_name, schema_name, object_name = parts
        else:
            continue
        columns = relation_columns(db_name, schema_name, object_name)
        if not columns:
            continue
        alias = (table.alias_or_name or object_name).lower()
        sources[alias] = columns
        sources[object_name.lower()] = columns
        ordered_sources.append(columns)

    result: list[tuple[str, str, bool]] = []

    def add_columns(columns):
        for name, data_type, nullable in columns:
            result.append((name, data_type, nullable))

    for projection in select.expressions:
        if isinstance(projection, exp.Star):
            for columns in ordered_sources:
                add_columns(columns)
            continue
        if (
            isinstance(projection, exp.Column)
            and isinstance(projection.this, exp.Star)
        ):
            qualifier = (projection.table or "").lower()
            add_columns(sources.get(qualifier, []))
            continue

        name = projection.alias_or_name or projection.sql()
        data_type = "VARCHAR"
        nullable = True
        if isinstance(projection, exp.Column):
            qualifier = (projection.table or "").lower()
            candidates = (
                sources.get(qualifier, [])
                if qualifier
                else [column for columns in ordered_sources for column in columns]
            )
            for column_name, column_type, column_nullable in candidates:
                if column_name.lower() == (projection.name or "").lower():
                    data_type, nullable = column_type, column_nullable
                    break
        result.append((name, data_type, nullable))
    return result


class IntrospectionCommandMixin:
    """Connection mixin for pg_get_viewdef and pg_type lookups."""

    def _handle_viewdef(self, call, callback) -> None:
        """Answer pg_get_viewdef(oid|name[, pretty]) from the live catalog."""
        argument, alias = call
        metadata = self.server.snapshot()
        view = None
        database_name = self.database or self.server.config.default_db_name
        schema_name = "public"

        if argument.isdigit():
            oid = int(argument)
            for database in (metadata.databases.values() if metadata else []):
                for schema_obj in database.schemas.values():
                    for candidate in schema_obj.views.values():
                        if candidate.oid == oid:
                            view = candidate
                            break
                    if view is not None:
                        break
                if view is not None:
                    break
        else:
            name = argument.strip()
            if "::" in name:
                name = name.split("::", 1)[0]
            name = name.strip().strip("'").replace("''", "'")
            parts = name.split(".")
            if len(parts) == 3:
                database_name, schema_name, name = parts
            elif len(parts) == 2:
                schema_name, name = parts
            database = lookup_name(metadata.databases, database_name) if metadata else None
            schema_obj = lookup_name(database.schemas, schema_name) if database else None
            view = lookup_name(schema_obj.views, name) if schema_obj else None

        if view is None:
            self.server.record_error()
            callback(
                (
                    "ERROR",
                    "42704",
                    f"view definition is not available: {argument}",
                ),
                is_error=True,
            )
            return

        column = alias or "pg_get_viewdef"
        self.send_reader(
            self._arrow_reader(pa.table({column: [view.sql]})),
            callback,
        )

    def _handle_type_info(self, oid: int, callback) -> None:
        """Answer pgJDBC's pg_type lookup without sending it to DataFusion."""
        name = _PG_TYPE_NAMES.get(oid)
        if name is None:
            self.send_reader(
                self._arrow_reader(
                    pa.table(
                        {
                            "in_schema": pa.array([], type=pa.bool_()),
                            "nspname": pa.array([], type=pa.string()),
                            "typname": pa.array([], type=pa.string()),
                        }
                    )
                ),
                callback,
            )
            return
        system_oids = {
            item.oid for item in SYSTEM_TYPES
        } | {item.array_oid for item in SYSTEM_TYPES}
        nspname = (
            "mdp"
            if oid in PG_UINT_PG_NAMES or oid in system_oids
            else "pg_catalog"
        )
        self.send_reader(
            self._arrow_reader(
                pa.table(
                    {
                        "in_schema": [True],
                        "nspname": [nspname],
                        "typname": [name],
                    }
                )
            ),
            callback,
        )
