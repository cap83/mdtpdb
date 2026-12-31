# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog DDL: databases, schemas, tables, views and schema moves."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import sqlglot
from sqlglot import exp

from mdtpdb.catalog.api.commands import (
    AlterObjectRename,
    AlterObjectSchema,
    CreateDatabase,
    CreateSchema,
    CreateTable,
    CreateView,
    RegisterTable,
)
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.enum_types import (
    enum_labels_from_type,
    enum_refs_from_metadata,
    register_enum_types,
)
from mdtpdb.catalog.metadata.model import (
    SYSTEM_SCHEMA,
    ColumnMetadata,
    DatabaseMetadata,
    Metadata,
    SchemaMetadata,
    TableMetadata,
    ViewMetadata,
)
from mdtpdb.catalog.operations.system_schema import SYSTEM_SCHEMA_OWNER_OID
from mdtpdb.runtime.logger import log
from mdtpdb.catalog.partitioning import is_supported_type
from mdtpdb.sql.text import lookup_name
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import RewriteError, SessionContext, rewrite_sql
from mdtpdb.storage.files.folder_parquet import ParquetFolderError, describe_parquet
from mdtpdb.storage.files.s3 import is_s3_uri
from mdtpdb.storage.json_types import is_json_data_type, with_json_columns
from mdtpdb.storage.type_codecs import storage_export_sql
from mdtpdb.storage.list_types import is_list_data_type

if TYPE_CHECKING:
    from mdtpdb.catalog.operations.service import CatalogService


class CatalogDDLService:
    """DDL operations against the catalog metadata graph."""

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog

    def _create_database(
        self,
        command: CreateDatabase,
        user: str | None = None,
        persist: bool = True,
    ) -> None:
        self.catalog._require_superuser(user, "CREATE DATABASE")
        md = Metadata.get()

        if command.name in md.databases:
            if command.if_not_exists:
                return None
            raise CatalogError(f"database '{command.name}' already exists")

        if is_s3_uri(command.location):
            raise CatalogError(
                "S3 is supported for external tables only; "
                "CREATE DATABASE LOCATION must be a local path"
            )

        location = Path(command.location or Path("data") / command.name)

        try:
            location.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CatalogError(
                f"cannot create database folder '{location}': {exc}"
            ) from exc

        if not location.is_dir():
            raise CatalogError(f"not a directory: {location}")

        owner = self.catalog._user(user)
        db = md.add_database(
            DatabaseMetadata(
                name=command.name,
                location=str(location),
                owner_oid=owner.oid if owner is not None else 0,
            )
        )
        db.add_schema(
            SchemaMetadata(
                database_id=0,
                name=self.catalog.default_schema,
                owner_oid=owner.oid if owner is not None else 0,
            )
        )
        db.add_schema(
            SchemaMetadata(
                database_id=0,
                name=SYSTEM_SCHEMA,
                owner_oid=SYSTEM_SCHEMA_OWNER_OID,
            )
        )

        if persist:
            self.catalog._persist()
        return None
    def _create_schema(
        self,
        command: CreateSchema,
        database_hint: str | None,
        user: str | None = None,
        persist: bool = True,
    ) -> None:
        db = self.catalog._database(database_hint)
        self.catalog._authorize(user, ("CREATE",), db, None)

        if command.name in db.schemas:
            if command.if_not_exists:
                return None
            raise CatalogError(
                f"schema '{command.name}' already exists in database '{db.name}'"
            )

        owner = self.catalog._user(user)
        schema = SchemaMetadata(
            database_id=db.id,
            name=command.name,
            owner_oid=owner.oid if owner is not None else 0,
        )
        db.add_schema(schema)
        self.catalog._apply_default_privileges(db, schema, schema, "schema", user)

        if persist:
            self.catalog._persist()
        return None
    def _create_table(
        self,
        command: CreateTable,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Create an empty managed table from a basic CREATE TABLE DDL."""
        db, schema, table_name = self.catalog._table_scope(
            command.parts, database_hint
        )
        existing = lookup_name(schema.tables, table_name)
        if existing is not None:
            if command.if_not_exists:
                return None
            raise CatalogError(
                f"table '{schema.name}.{table_name}' already exists"
            )
        self.catalog._authorize(user, ("CREATE",), db, schema)

        connection = duckdb.connect(":memory:")
        try:
            register_enum_types(
                connection, enum_refs_from_metadata(Metadata.get())
            )
            connection.execute(
                'CREATE TABLE "__mdtp_empty" ('
                + command.columns_sql
                + ")"
            )
            columns = connection.execute(
                'DESCRIBE "__mdtp_empty"'
            ).fetchall()
            empty_columns = [
                {
                    "name": row[0],
                    "data_type": str(row[1]),
                    "nullable": str(row[2] or "").upper() == "YES",
                }
                for row in columns
            ]
            # Write parquet-lossy logical types in their storage form.  The
            # catalog is restored from DESCRIBE below, so the read rewrite
            # can cast the physical text back to the logical DuckDB type.
            data = connection.sql(
                storage_export_sql(
                    'SELECT * FROM "__mdtp_empty" WHERE FALSE',
                    empty_columns,
                )
            ).to_arrow_table()

            # Arrow has no native JSON type: to_arrow_table() turns
            # DuckDB JSON into a plain string.  Restore the arrow.json
            # extension before the empty parquet is written.
            json_columns = [
                row[0]
                for row in columns
                if is_json_data_type(row[1])
            ]
            data = with_json_columns(data, json_columns)
        except Exception as exc:
            raise CatalogError(f"cannot parse CREATE TABLE columns: {exc}") from exc
        finally:
            connection.close()

        if command.partition_strategy:
            strategy = command.partition_strategy.lower()
            if strategy not in ("range", "list"):
                raise CatalogError(
                    "PARTITION BY supports RANGE and LIST"
                )
            if not command.partition_column:
                raise CatalogError("PARTITION BY requires a column")
            column = next(
                (
                    item
                    for item in data.schema
                    if item.name.lower() == command.partition_column.lower()
                ),
                None,
            )
            if column is None:
                raise CatalogError(
                    f"partition column '{command.partition_column}' does not exist"
                )
            column_types = {
                row[0].lower(): str(row[1]) for row in columns
            }
            partition_type = column_types.get(column.name.lower(), str(column.type))
            if not is_supported_type(partition_type):
                raise CatalogError(
                    f"partition column '{column.name}' has unsupported type "
                    f"{partition_type}; supported: integer, date, timestamp, text, decimal"
                )
            owner = self.catalog._user(user)
            folder = Path(db.location) / schema.name / table_name
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(f"cannot create table folder '{folder}': {exc}") from exc
            table = TableMetadata(
                schema_id=schema.id,
                name=table_name,
                location=str(folder),
                partition_strategy=strategy,
                partition_column=column.name,
                partition_columns=[column.name],
                owner_oid=owner.oid if owner is not None else 0,
            )
            for index, item in enumerate(data.schema):
                table.add_column(
                    ColumnMetadata(
                        table_id=0,
                        name=item.name,
                        data_type=column_types.get(item.name.lower(), str(item.type)),
                        nullable=bool(item.nullable),
                        ordinal=index,
                    )
                )
            schema.add_table(table)
            self.catalog.enums.ensure_for_table(
                db, schema, table, persist=False
            )
            self.catalog._apply_default_privileges(db, schema, table, "table", user)
            self.catalog._persist()
            return None

        self.catalog.ingest(
            command.parts,
            data,
            database_hint=database_hint,
            user=user,
            mode="append",
        )
        described_types = {
            row[0].lower(): str(row[1]) for row in columns
        }
        _, schema_after, name_after = self.catalog._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema_after.tables, name_after)
        changed = False
        if table is not None:
            for column in table.columns:
                data_type = described_types.get(column.name.lower())
                if data_type and column.data_type != data_type:
                    column.data_type = data_type
                    changed = True
            if table is not None:
                if self.catalog.enums.ensure_for_table(
                    db, schema_after, table, persist=False
                ):
                    changed = True
            if changed:
                self.catalog._touch(table)
                self.catalog._persist()
        return None
    def _register_table(
        self,
        command: RegisterTable,
        database_hint: str | None,
        files: list[str] | None = None,
        user: str | None = None,
        columns: list[dict] | None = None,
        persist: bool = True,
    ) -> None:
        db, schema, table_name = self.catalog._table_scope(command.parts, database_hint)
        self.catalog._authorize(user, ("CREATE",), db, schema)

        if lookup_name(schema.tables, table_name) is not None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' is already registered"
            )

        if columns is None:
            try:
                columns = describe_parquet(self.catalog._duck, command.location)
            except ParquetFolderError as exc:
                raise CatalogError(str(exc)) from exc

        owner = self.catalog._user(user)
        table = TableMetadata(
            schema_id=schema.id,
            name=table_name,
            location=command.location,
            tags=list(command.tags),
            files=list(files or []),
            owner_oid=owner.oid if owner is not None else 0,
        )
        for index, column in enumerate(columns):
            table.add_column(
                ColumnMetadata(
                    table_id=0,
                    name=column["name"],
                    data_type=column["data_type"],
                    nullable=column["nullable"],
                    ordinal=index,
                )
            )

        schema.add_table(table)
        self.catalog._apply_default_privileges(db, schema, table, "table", user)
        self.catalog.enums.ensure_for_table(db, schema, table, persist=False)

        if persist:
            self.catalog._persist()
        return None
    def _create_view(
        self,
        command: CreateView,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, name = self.catalog._table_scope(command.parts, database_hint)

        if lookup_name(schema.tables, name) or lookup_name(schema.views, name):
            raise CatalogError(f"'{schema.name}.{name}' already exists")

        self.catalog._authorize(user, ("CREATE",), database, schema)

        # The view owner is the creator. Validate that the creator can read
        # everything the view references; a view must not become a way to
        # expose a table the owner could not read directly.
        try:
            rewrite_sql(
                command.sql,
                Metadata.get(),
                SessionContext(user=user, database=database.name),
                temp_tables=set(),
            )
        except RewriteError as exc:
            raise CatalogError(
                f"view definition failed permission validation: {exc}"
            ) from exc

        owner = self.catalog._user(user)
        view = ViewMetadata(
            schema_id=schema.id,
            name=name,
            sql=command.sql,
            owner_oid=owner.oid if owner is not None else 0,
        )
        schema.add_view(view)
        self.catalog._apply_default_privileges(
            database,
            schema,
            view,
            "table",
            user,
        )

        self.catalog._persist()
        return None
    def _qualify_view_sql(self, sql: str, database, schema) -> str:
        """Qualify references to objects in the view's current schema.

        A view stores SQL text rather than bound dependencies. When the view is
        moved, unqualified references must keep pointing at the old schema.
        """
        try:
            expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
        except Exception as exc:
            raise CatalogError(
                f"cannot rewrite view definition for schema move: {exc}"
            ) from exc

        cte_names = {
            cte.alias.lower()
            for cte in expression.find_all(exp.CTE)
            if getattr(cte, "alias", None)
        }

        for table in expression.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                continue

            parts = [
                part.name
                for part in (
                    table.args.get("catalog"),
                    table.args.get("db"),
                    table.this,
                )
                if part is not None
            ]
            if not parts:
                continue

            if len(parts) == 1:
                name = parts[0]
                if name.lower() in cte_names:
                    continue
                if (
                    lookup_name(schema.tables, name) is None
                    and lookup_name(schema.views, name) is None
                ):
                    continue
                table.set("catalog", exp.to_identifier(database.name))
                table.set("db", exp.to_identifier(schema.name))
            elif len(parts) == 2 and parts[0].lower() == schema.name.lower():
                table.set("catalog", exp.to_identifier(database.name))

        return expression.sql(dialect=MdtpDuckDB)
    def _dependent_view_updates(
        self,
        database,
        source_schema,
        target_schema,
        object_name: str,
    ):
        """Rewrite views that still point at the object in its old schema."""
        updates = []
        for view_schema in database.schemas.values():
            for view in view_schema.views.values():
                try:
                    expression = sqlglot.parse_one(
                        view.sql, read=MdtpDuckDB
                    )
                except Exception:
                    # An unparsable view cannot be safely rewritten. Leave it
                    # unchanged; the move itself is still allowed.
                    continue

                cte_names = {
                    cte.alias.lower()
                    for cte in expression.find_all(exp.CTE)
                    if getattr(cte, "alias", None)
                }
                changed = False
                for table in expression.find_all(exp.Table):
                    if not isinstance(table.this, exp.Identifier):
                        continue
                    parts = [
                        part.name
                        for part in (
                            table.args.get("catalog"),
                            table.args.get("db"),
                            table.this,
                        )
                        if part is not None
                    ]
                    if not parts or parts[-1].lower() != object_name.lower():
                        continue
                    if len(parts) == 1:
                        if (
                            view_schema.name.lower()
                            != source_schema.name.lower()
                            or parts[0].lower() in cte_names
                        ):
                            continue
                        table.set(
                            "catalog", exp.to_identifier(database.name)
                        )
                        table.set(
                            "db", exp.to_identifier(target_schema.name)
                        )
                        changed = True
                    elif len(parts) == 2:
                        if parts[0].lower() != source_schema.name.lower():
                            continue
                        table.set(
                            "catalog", exp.to_identifier(database.name)
                        )
                        table.set(
                            "db", exp.to_identifier(target_schema.name)
                        )
                        changed = True
                    elif len(parts) == 3:
                        if (
                            parts[0].lower() == database.name.lower()
                            and parts[1].lower() == source_schema.name.lower()
                        ):
                            table.set(
                                "db", exp.to_identifier(target_schema.name)
                            )
                            changed = True

                if changed:
                    updates.append(
                        (
                            view,
                            view.sql,
                            expression.sql(dialect=MdtpDuckDB),
                        )
                    )
        return updates
    def _alter_object_schema(
        self,
        command: AlterObjectSchema,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Move a table or view to another schema in the same database."""
        database, source_schema, name = self.catalog._table_scope(
            command.parts, database_hint
        )
        target_schema = lookup_name(database.schemas, command.new_schema)
        if target_schema is None:
            raise CatalogError(
                f"schema '{command.new_schema}' not found in database "
                f"'{database.name}'"
            )

        if target_schema.name.lower() == source_schema.name.lower():
            return None

        if command.kind == "view":
            obj = lookup_name(source_schema.views, name)
            if obj is None:
                raise CatalogError(
                    f"view '{source_schema.name}.{name}' does not exist"
                )
            if lookup_name(target_schema.views, name) is not None:
                raise CatalogError(
                    f"view '{target_schema.name}.{name}' already exists"
                )
            if lookup_name(target_schema.tables, name) is not None:
                raise CatalogError(
                    f"table '{target_schema.name}.{name}' already exists"
                )
        else:
            obj = lookup_name(source_schema.tables, name)
            if obj is None:
                raise CatalogError(
                    f"table '{source_schema.name}.{name}' does not exist"
                )
            if (
                lookup_name(target_schema.tables, name) is not None
                or lookup_name(target_schema.views, name) is not None
            ):
                raise CatalogError(
                    f"relation '{target_schema.name}.{name}' already exists"
                )

        self.catalog._require_object_owner(
            user, obj, f"move {command.kind}"
        )
        self.catalog._authorize(user, ("CREATE",), database, target_schema)

        old_view_sql = getattr(obj, "sql", None)
        new_view_sql = None
        if command.kind == "view":
            new_view_sql = self.catalog._qualify_view_sql(
                obj.sql, database, source_schema
            )

        dependent_views = self.catalog._dependent_view_updates(
            database,
            source_schema,
            target_schema,
            name,
        )

        source_folder = None
        target_folder = None
        old_location = getattr(obj, "location", None)
        moved = False
        move_intent = None

        if (
            command.kind == "table"
            and (obj.files or obj.partition_strategy)
            and not is_s3_uri(str(old_location or ""))
        ):
            source_folder = Path(
                old_location
                or (Path(database.location) / source_schema.name / name)
            ).resolve()
            target_folder = (
                Path(database.location) / target_schema.name / name
            ).resolve()

            if source_folder != target_folder:
                self.catalog.assert_no_active_readers(
                    "ALTER TABLE ... SET SCHEMA"
                )
                if not source_folder.is_dir():
                    raise CatalogError(
                        f"table folder does not exist: {source_folder}"
                    )
                if target_folder.exists():
                    raise CatalogError(
                        f"target table folder already exists: {target_folder}"
                    )
                try:
                    target_folder.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CatalogError(
                        f"cannot create target schema folder: {exc}"
                    ) from exc
                move_intent = self.catalog.moves.new_intent(
                    kind="alter_schema",
                    table_id=obj.id,
                    target_schema_id=target_schema.id,
                    source_path=source_folder,
                    target_path=target_folder,
                )
                self.catalog.moves.begin(move_intent)
                try:
                    self.catalog.moves.rename(move_intent)
                except Exception:
                    try:
                        self.catalog.moves.abort(move_intent.operation_id)
                    except Exception:
                        log.exception(
                            "catalog: cannot clear failed schema-move intent"
                        )
                    raise
                moved = True

        try:
            if command.kind == "view":
                source_schema.views.pop(name, None)
                if new_view_sql is not None:
                    obj.sql = new_view_sql
                target_schema.add_view(obj)
            else:
                source_schema.tables.pop(name, None)
                if moved:
                    obj.location = str(target_folder)
                target_schema.add_table(obj)

            for view, _old_sql, new_sql in dependent_views:
                view.sql = new_sql

            if move_intent is not None:
                self.catalog._commit_move_changes(move_intent.operation_id)
            else:
                self.catalog._persist()
        except Exception as exc:
            # Restore both the in-memory catalog and the physical folder.
            try:
                for view, old_sql, _new_sql in dependent_views:
                    view.sql = old_sql
                if command.kind == "view":
                    target_schema.views.pop(name, None)
                    source_schema.views[name] = obj
                    obj.schema_id = source_schema.id
                    if old_view_sql is not None:
                        obj.sql = old_view_sql
                else:
                    target_schema.tables.pop(name, None)
                    source_schema.tables[name] = obj
                    obj.schema_id = source_schema.id
                    obj.location = old_location
                    if moved and move_intent is not None:
                        self.catalog.moves.rollback(move_intent)
                        self.catalog.moves.abort(move_intent.operation_id)
            except Exception:
                log.exception(
                    "catalog: failed to roll back schema move for %s.%s",
                    source_schema.name,
                    name,
                )
            raise CatalogError(
                f"cannot move {command.kind} '{source_schema.name}.{name}': {exc}"
            ) from exc

        if move_intent is not None:
            # The database commit already completed and removed the intent.
            # A publish failure must not roll back the filesystem move.
            self.catalog.publish()

        log.info(
            "catalog: moved %s %s.%s to schema %s",
            command.kind,
            source_schema.name,
            name,
            target_schema.name,
        )
        return None

    def _alter_object_rename(
        self,
        command: AlterObjectRename,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Rename a table or view within its current schema."""
        database, schema, name = self.catalog._table_scope(
            command.parts, database_hint
        )
        new_name = command.new_name

        table = lookup_name(schema.tables, name)
        view = lookup_name(schema.views, name)
        if command.kind == "view":
            obj = view
            actual_kind = "view"
        else:
            # dbt-postgres emits ALTER TABLE for both tables and views.
            obj = table if table is not None else view
            actual_kind = "table" if table is not None else "view"

        if obj is None:
            raise CatalogError(
                f"{command.kind} '{schema.name}.{name}' does not exist"
            )
        if new_name.lower() == name.lower():
            return None
        if (
            lookup_name(schema.tables, new_name) is not None
            or lookup_name(schema.views, new_name) is not None
        ):
            raise CatalogError(
                f"relation '{schema.name}.{new_name}' already exists"
            )

        self.catalog._require_object_owner(
            user, obj, f"rename {actual_kind}"
        )

        old_location = getattr(obj, "location", None)
        source_folder = None
        target_folder = None
        moved = False
        move_intent = None

        if (
            actual_kind == "table"
            and (obj.files or obj.partition_strategy)
            and not is_s3_uri(str(old_location or ""))
        ):
            source_folder = Path(
                old_location
                or (Path(database.location) / schema.name / name)
            ).resolve()
            target_folder = (
                Path(database.location) / schema.name / new_name
            ).resolve()

            if source_folder != target_folder:
                self.catalog.assert_no_active_readers(
                    "ALTER TABLE ... RENAME"
                )
                if not source_folder.is_dir():
                    raise CatalogError(
                        f"table folder does not exist: {source_folder}"
                    )
                if target_folder.exists():
                    raise CatalogError(
                        f"target table folder already exists: {target_folder}"
                    )
                try:
                    target_folder.parent.mkdir(
                        parents=True, exist_ok=True
                    )
                except OSError as exc:
                    raise CatalogError(
                        f"cannot create target schema folder: {exc}"
                    ) from exc
                move_intent = self.catalog.moves.new_intent(
                    kind="rename_table",
                    table_id=obj.id,
                    target_schema_id=schema.id,
                    source_path=source_folder,
                    target_path=target_folder,
                )
                self.catalog.moves.begin(move_intent)
                try:
                    self.catalog.moves.rename(move_intent)
                except Exception:
                    try:
                        self.catalog.moves.abort(move_intent.operation_id)
                    except Exception:
                        log.exception(
                            "catalog: cannot clear failed rename intent"
                        )
                    raise
                moved = True

        try:
            if actual_kind == "view":
                schema.views.pop(name, None)
                obj.name = new_name
                schema.add_view(obj)
            else:
                schema.tables.pop(name, None)
                obj.name = new_name
                if moved:
                    obj.location = str(target_folder)
                schema.add_table(obj)

            if move_intent is not None:
                self.catalog._commit_move_changes(move_intent.operation_id)
            else:
                self.catalog._persist()
        except Exception as exc:
            try:
                if actual_kind == "view":
                    schema.views.pop(new_name, None)
                    obj.name = name
                    schema.views[name] = obj
                else:
                    schema.tables.pop(new_name, None)
                    obj.name = name
                    obj.location = old_location
                    schema.tables[name] = obj
                    if moved and move_intent is not None:
                        self.catalog.moves.rollback(move_intent)
                        self.catalog.moves.abort(move_intent.operation_id)
            except Exception:
                log.exception(
                    "catalog: failed to roll back rename for %s.%s",
                    schema.name,
                    name,
                )
            raise CatalogError(
                f"cannot rename {actual_kind} '{schema.name}.{name}': {exc}"
            ) from exc

        if move_intent is not None:
            self.catalog.publish()

        log.info(
            "catalog: renamed %s %s.%s to %s",
            actual_kind,
            schema.name,
            name,
            new_name,
        )
        return None
