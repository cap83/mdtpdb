# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Live catalog source for riffq pg_catalog/information_schema metadata."""

from __future__ import annotations

from mdtpdb.catalog.enum_types import (
    enum_labels_from_type,
    enum_refs_from_metadata,
    find_enum_ref,
)
from mdtpdb.sql.text import lookup_name
from mdtpdb.protocols.postgres.handlers.introspection import _pg_type_oid, _view_column_rows
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError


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

        callback(rows)

    def columns(self, database, schema, relation, callback) -> None:
        metadata = self.server.snapshot()
        db = lookup_name(metadata.databases, database) if metadata else None
        schema_obj = lookup_name(db.schemas, schema) if db else None
        table = lookup_name(schema_obj.tables, relation) if schema_obj else None
        view = lookup_name(schema_obj.views, relation) if schema_obj else None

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
