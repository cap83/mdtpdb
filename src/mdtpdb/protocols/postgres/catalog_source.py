# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Live catalog source for riffq pg_catalog/information_schema metadata."""

from __future__ import annotations

import pyarrow as pa

from mdtpdb.catalog.enum_types import (
    enum_labels_from_type,
    enum_refs_from_metadata,
    find_enum_ref,
)
from mdtpdb.catalog.metadata.model import SYSTEM_SCHEMA
from mdtpdb.sql.text import lookup_name
from mdtpdb.protocols.postgres.handlers.introspection import _pg_type_oid, _view_column_rows
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError
from mdtpdb.system_views.catalog import system_view_schema
from mdtpdb.system_views.registry import SYSTEM_VIEW_NAMES, system_view_oid


def _arrow_type_oid(data_type) -> int:
    """Map a system-view Arrow field to its PostgreSQL type OID."""
    if pa.types.is_dictionary(data_type):
        return _arrow_type_oid(data_type.value_type)
    if pa.types.is_boolean(data_type):
        return 16
    if pa.types.is_int8(data_type) or pa.types.is_int16(data_type):
        return 21
    if pa.types.is_int32(data_type):
        return 23
    if pa.types.is_int64(data_type):
        return 20
    if pa.types.is_uint8(data_type) or pa.types.is_uint16(data_type):
        return 21
    if pa.types.is_uint32(data_type) or pa.types.is_uint64(data_type):
        return 20
    if pa.types.is_float32(data_type):
        return 700
    if pa.types.is_float64(data_type):
        return 701
    if pa.types.is_string(data_type) or pa.types.is_large_string(data_type):
        return 25
    if hasattr(pa.types, "is_string_view") and pa.types.is_string_view(data_type):
        return 25
    if pa.types.is_binary(data_type) or pa.types.is_large_binary(data_type):
        return 17
    if pa.types.is_timestamp(data_type):
        return 1184 if data_type.tz else 1114
    if pa.types.is_date32(data_type) or pa.types.is_date64(data_type):
        return 1082
    if pa.types.is_time32(data_type) or pa.types.is_time64(data_type):
        return 1083
    if pa.types.is_decimal(data_type):
        return 1700
    if pa.types.is_duration(data_type):
        return 1186
    if (
        pa.types.is_list(data_type)
        or pa.types.is_large_list(data_type)
        or pa.types.is_fixed_size_list(data_type)
    ):
        return 1009
    if pa.types.is_struct(data_type) or pa.types.is_map(data_type):
        return 114
    return 25


class _PgCatalogSource:
    """Live metadata source for the riffq pg_catalog/information_schema.

    One instance is created per user by riffq's per-connection catalog context.
    Without a user the source remains the bootstrap/open variant.
    """

    def __init__(self, server, user: str | None = None) -> None:
        self.server = server
        self.user = user

    def for_user(self, user: str) -> "_PgCatalogSource":
        return _PgCatalogSource(self.server, user)

    def _allowed(self, metadata, database, schema, relation) -> bool:
        if not self.user:
            return True
        try:
            PermissionChecker(metadata, self.user).check(
                ("SELECT", "INSERT", "CREATE", "DELETE", "ALL"),
                database,
                schema,
                relation,
            )
        except RewriteError:
            return False
        return True

    def databases(self, callback) -> None:
        metadata = self.server.snapshot()
        callback(
            [
                {
                    "oid": database.oid,
                    "name": database.name,
                    "datdba": database.owner_oid,
                }
                for database in (metadata.databases.values() if metadata else [])
            ]
        )

    def schemas(self, database, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        callback(
            [
                {
                    "oid": schema.oid,
                    "name": schema.name,
                    "owner_oid": schema.owner_oid,
                }
                for schema in (db.schemas.values() if db else [])
            ]
        )

    def enum_types(self, database, schema, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        schema_obj = lookup_name(db.schemas, schema) if db else None
        callback(
            [
                {
                    "oid": enum_type.oid,
                    "array_oid": enum_type.array_oid,
                    "namespace_oid": schema_obj.oid,
                    "name": enum_type.name,
                    "labels": list(enum_type.labels),
                    "owner_oid": enum_type.owner_oid or None,
                }
                for enum_type in (
                    schema_obj.enum_types.values() if schema_obj else []
                )
            ]
        )

    def relations(self, database, schema, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        schema_obj = lookup_name(db.schemas, schema) if db else None

        tables = [
            table
            for table in (schema_obj.tables.values() if schema_obj else [])
            if db is not None
            and schema_obj is not None
            and self._allowed(metadata, db, schema_obj, table)
        ]
        views = [
            view
            for view in (schema_obj.views.values() if schema_obj else [])
            if db is not None
            and schema_obj is not None
            and self._allowed(metadata, db, schema_obj, view)
        ]

        rows = [
            {
                "oid": table.oid,
                "reltype_oid": table.oid + 1_000_000,
                "name": table.name,
                "kind": "table",
                "owner_oid": table.owner_oid,
                "has_index": False,
            }
            for table in tables
        ]

        rows.extend(
            {
                "oid": view.oid,
                "reltype_oid": view.oid + 1_000_000,
                "name": view.name,
                "kind": "view",
                "owner_oid": view.owner_oid,
                "has_index": False,
            }
            for view in views
        )

        if schema_obj is not None and schema_obj.name.lower() == SYSTEM_SCHEMA:
            for name in sorted(SYSTEM_VIEW_NAMES):
                oid = system_view_oid(name)
                if oid is None:
                    continue
                rows.append(
                    {
                        "oid": oid,
                        "reltype_oid": oid + 1_000_000,
                        "name": name,
                        "kind": "view",
                        "owner_oid": schema_obj.owner_oid,
                        "has_index": False,
                    }
                )

        callback(rows)

    def columns(self, database, schema, relation, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        schema_obj = lookup_name(db.schemas, schema) if db else None
        table = lookup_name(schema_obj.tables, relation) if schema_obj else None
        view = lookup_name(schema_obj.views, relation) if schema_obj else None

        if schema_obj is not None and schema_obj.name.lower() == SYSTEM_SCHEMA:
            system_schema = system_view_schema(relation)
            if system_schema is not None:
                callback(
                    [
                        {
                            "name": field.name,
                            "type_oid": _arrow_type_oid(field.type),
                            "nullable": bool(field.nullable),
                        }
                        for field in system_schema
                    ]
                )
                return

        if table is not None and not self._allowed(
            metadata, db, schema_obj, table
        ):
            table = None
        if view is not None and not self._allowed(
            metadata, db, schema_obj, view
        ):
            view = None

        if table is not None:
            columns = [
                (column.name, column.data_type, bool(column.nullable))
                for column in table.columns
            ]
        elif view is not None:
            columns = _view_column_rows(
                metadata, db.name, schema_obj.name, view
            )
        else:
            columns = []

        enum_refs = enum_refs_from_metadata(metadata) if metadata else []

        def _column_oid(data_type: str) -> int:
            parsed = enum_labels_from_type(data_type)
            if parsed is not None:
                ref = find_enum_ref(
                    enum_refs,
                    parsed[0],
                    database_name=db.name if db else None,
                )
                if ref is not None:
                    return ref.array_oid if parsed[1] else ref.oid
            return _pg_type_oid(data_type)

        callback(
            [
                {
                    "name": name,
                    "type_oid": _column_oid(data_type),
                    "nullable": nullable,
                }
                for name, data_type, nullable in columns
            ]
        )
