# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Generate executable DDL for catalog objects.

Clients should not reconstruct MDTPDB types from PostgreSQL/Arrow metadata:
array metadata exposes OIDs or Arrow lists, while the catalog stores the
original DuckDB type (for example ``UUID[]`` or ``INTEGER[][]``). This service
is the authoritative server-side DDL script generator.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import (
    DatabaseMetadata,
    Metadata,
    SchemaMetadata,
    TableMetadata,
    ViewMetadata,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import PermissionChecker
from mdtpdb.sql.text import (
    lookup_name,
    quote_identifier,
    quote_string_literal,
)


class CatalogScriptingService:
    """Catalog-side DDL script generation."""

    def __init__(self, catalog) -> None:
        self.catalog = catalog

    def get_ddl(
        self,
        object_name: str,
        *,
        database_hint: str | None = None,
        schema_hint: str | None = None,
        user: str | None = None,
    ) -> str:
        db, schema, name = self._resolve_scope(
            self._name_parts(object_name),
            database_hint=database_hint,
            schema_hint=schema_hint,
        )
        checker = PermissionChecker(Metadata.get(), user)
        table = lookup_name(schema.tables, name)
        if table is not None:
            checker.check_select(db, schema, table)
            return self._table_ddl(db, schema, table)
        view = lookup_name(schema.views, name)
        if view is not None:
            checker.check_select(db, schema, view)
            return self._view_ddl(db, schema, view)
        raise CatalogError(
            f"object '{db.name}.{schema.name}.{name}' not found"
        )

    @staticmethod
    def _name_parts(object_name: str) -> list[str]:
        text = (object_name or "").strip()
        if not text:
            raise CatalogError("object name is required")
        try:
            statement = sqlglot.parse_one(
                f"SELECT * FROM {text}",
                read=MdtpDuckDB,
            )
        except Exception as exc:
            raise CatalogError(f"invalid object name '{object_name}'") from exc
        tables = list(statement.find_all(exp.Table))
        if len(tables) != 1:
            raise CatalogError(f"invalid object name '{object_name}'")
        table = tables[0]
        parts = [
            part
            for part in (table.catalog, table.db, table.name)
            if part
        ]
        if not parts or len(parts) > 3:
            raise CatalogError(f"invalid object name '{object_name}'")
        return parts

    def _resolve_scope(
        self,
        parts: list[str],
        *,
        database_hint: str | None,
        schema_hint: str | None,
    ) -> tuple[DatabaseMetadata, SchemaMetadata, str]:
        md = Metadata.get()
        if len(parts) == 3:
            db_name, schema_name, object_name = parts
            db = md.get_database(db_name)
            if db is None:
                raise CatalogError(f"database '{db_name}' not found")
        elif len(parts) == 2:
            schema_name, object_name = parts
            db = self.catalog._database(database_hint)
        elif len(parts) == 1:
            schema_name = schema_hint or self.catalog.default_schema
            object_name = parts[0]
            db = self.catalog._database(database_hint)
        else:
            raise CatalogError("invalid object name")

        schema = lookup_name(db.schemas, schema_name)
        if schema is None:
            raise CatalogError(
                f"schema '{schema_name}' not found in database '{db.name}'"
            )
        return db, schema, object_name

    @staticmethod
    def _qualified(
        db: DatabaseMetadata,
        schema: SchemaMetadata,
        name: str,
    ) -> str:
        return ".".join(
            quote_identifier(part)
            for part in (db.name, schema.name, name)
        )

    @staticmethod
    def _column_sql(column) -> str:
        nullability = " NOT NULL" if not column.nullable else ""
        return (
            f"    {quote_identifier(column.name)} "
            f"{column.data_type}{nullability}"
        )

    def _table_ddl(
        self,
        db: DatabaseMetadata,
        schema: SchemaMetadata,
        table: TableMetadata,
    ) -> str:
        qualified = self._qualified(db, schema, table.name)
        is_external = (
            not table.files
            and not table.partitions
            and not table.partition_strategy
        )
        if is_external:
            if not table.location:
                raise CatalogError(
                    f"external table '{table.name}' has no location"
                )
            tags = ""
            if table.tags:
                rendered = ", ".join(
                    quote_string_literal(tag) for tag in table.tags
                )
                tags = f" TAGS ({rendered})"
            return (
                f"REGISTER TABLE {qualified} "
                f"FROM {quote_string_literal(table.location)}{tags};"
            )

        columns = sorted(
            table.columns,
            key=lambda column: (column.ordinal, column.name),
        )
        body = ",\n".join(self._column_sql(column) for column in columns)
        ddl = f"CREATE TABLE {qualified} (\n{body}\n)"
        if table.partition_strategy and table.partition_column:
            ddl += (
                f"\nPARTITION BY {table.partition_strategy.upper()} "
                f"({quote_identifier(table.partition_column)})"
            )
        statements = [ddl + ";"]
        if table.partition_interval:
            statements.append(
                f"ALTER TABLE {qualified} SET PARTITION INTERVAL "
                f"{quote_string_literal(table.partition_interval)};"
            )
        if table.partition_retention:
            statements.append(
                f"ALTER TABLE {qualified} SET PARTITION RETENTION "
                f"{quote_string_literal(table.partition_retention)};"
            )
        return "\n".join(statements)

    def _view_ddl(
        self,
        db: DatabaseMetadata,
        schema: SchemaMetadata,
        view: ViewMetadata,
    ) -> str:
        qualified = self._qualified(db, schema, view.name)
        query = (view.sql or "").strip().rstrip(";").strip()
        if not query:
            raise CatalogError(f"view '{view.name}' has no definition")
        return f"CREATE VIEW {qualified} AS\n{query};"
