"""
Catalog operations: creating databases and schemas, registering parquet
tables, inspecting state.

They live in the parent process, which owns the DuckDB catalog. Sessions see
changes through the metadata snapshot published after every
operation.
"""

import functools
import shutil
from pathlib import Path
from uuid import uuid4

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.catalog.errors import CatalogError
from mdtpdb.catalog.lock import CatalogLock
from mdtpdb.catalog.partitions import CatalogPartitionService
from mdtpdb.catalog.permissions import CatalogPermissionsService
from mdtpdb.catalog.transfer import CatalogTransferService
from mdtpdb.catalog.writes import CatalogWriteService
from mdtpdb.core.sqltext import lookup_name, quote_identifier

from mdtpdb.catalog.commands import (
    AlterDefaultPrivileges,
    AlterObjectSchema,
    AlterOwner,
    AlterPartition,
    AlterPartitionPolicy,
    CreateDatabase,
    PartitionTable,
    CreateSchema,
    CreateTable,
    CreateView,
    DetachTable,
    Drop,
    Grant,
    RegisterTable,
    ReassignOwned,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    TruncateTable,
)
from mdtpdb.catalog.metadata import (
    DEFAULT_SCHEMA,
    ColumnMetadata,
    DatabaseMetadata,
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    MetadataObject,
    PartitionMetadata,
    RoleMetadata,
    RoleUserMetadata,
    SchemaMetadata,
    TableMetadata,
    UserMetadata,
    ViewMetadata,
)
from mdtpdb.core.logger import log
from mdtpdb.core.partitioning import (
    DATE_TYPES,
    TIMESTAMP_TYPES,
    canonical_value,
    find_partition,
    is_supported_type,
    normalize_value,
    parse_interval,
    partition_plan,
    retention_cutoff,
    type_name,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    RewriteError,
    SessionContext,
    rewrite_sql,
)
from mdtpdb.storage.files import FileStore
from mdtpdb.storage.folder_parquet import ParquetFolderError, describe_parquet
from mdtpdb.storage.s3 import is_s3_uri


def _synchronized(method):
    """Serialize metadata mutations on the single catalog lock."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class CatalogService:
    """
    Repository plus snapshot publication in one place.

    `publish` is a no-argument callback (reload the catalog and publish a new
    snapshot version).
    """

    def __init__(
        self,
        repository,
        publish,
        default_database: str | None = None,
        default_schema: str = DEFAULT_SCHEMA,
    ) -> None:
        self.repository = repository
        self.publish = publish
        self.default_database = default_database
        self.default_schema = default_schema

        self._lock = CatalogLock()
        self._duck = duckdb.connect(":memory:")
        self.transfer = CatalogTransferService(self)
        self.permissions = CatalogPermissionsService(self)
        self.partitions = CatalogPartitionService(self)
        self.writes = CatalogWriteService(self)

    def lock_snapshot(self) -> dict:
        """Owner/waiters for mdp.sessions diagnostics."""
        return self._lock.snapshot()

    # --- backup -----------------------------------------------------------


    def backup_metadata(
        self,
        target,
        metadata_db: str | None = None,
    ) -> dict:
        """Copy the live catalog to a standalone DuckDB file."""
        return self.transfer.backup_metadata(target, metadata_db)

    # --- entry point ------------------------------------------------------

    @_synchronized
    def execute(
        self,
        command,
        database_hint: str | None = None,
        user: str | None = None,
    ) -> pa.Table | None:
        with self._lock:
            if isinstance(command, ShowDatabases):
                return self._show_databases()
            if isinstance(command, ShowSchemas):
                return self._show_schemas(database_hint)
            if isinstance(command, ShowTables):
                return self._show_tables(database_hint, user)
            if isinstance(command, CreateDatabase):
                return self._create_database(command, user)
            if isinstance(command, CreateSchema):
                return self._create_schema(command, database_hint, user)
            if isinstance(command, CreateTable):
                return self._create_table(command, database_hint, user)
            if isinstance(command, RegisterTable):
                return self._register_table(
                    command,
                    database_hint,
                    user=user,
                )
            if isinstance(command, CreateView):
                return self._create_view(command, database_hint, user)
            if isinstance(command, AlterObjectSchema):
                return self._alter_object_schema(
                    command, database_hint, user
                )
            if isinstance(command, TruncateTable):
                return self._truncate_table(
                    command, database_hint, user
                )
            if isinstance(command, DetachTable):
                return self._detach_table(
                    command, database_hint, user
                )
            if isinstance(command, AlterPartition):
                return self._alter_partition(
                    command, database_hint, user
                )
            if isinstance(command, AlterPartitionPolicy):
                return self._alter_partition_policy(
                    command, database_hint, user
                )
            if isinstance(command, PartitionTable):
                return self._partition_table(
                    command, database_hint, user
                )
            if isinstance(command, Drop):
                return self._drop(command, database_hint, user)
            if isinstance(command, Grant):
                return self._grant(command, database_hint, user)
            if isinstance(command, AlterDefaultPrivileges):
                return self._alter_default_privileges(
                    command,
                    database_hint,
                    user,
                )
            if isinstance(command, AlterOwner):
                return self._alter_owner(command, database_hint, user)
            if isinstance(command, ReassignOwned):
                return self._reassign_owned(command, user)

            raise CatalogError(f"unsupported command: {type(command).__name__}")

    # --- operations -------------------------------------------------------

    def _create_database(
        self,
        command: CreateDatabase,
        user: str | None = None,
    ) -> None:
        self._require_superuser(user, "CREATE DATABASE")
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

        owner = self._user(user)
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
                name=self.default_schema,
                owner_oid=owner.oid if owner is not None else 0,
            )
        )

        self._persist()
        return None

    def _create_schema(
        self,
        command: CreateSchema,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        db = self._database(database_hint)
        self._authorize(user, ("CREATE",), db, None)

        if command.name in db.schemas:
            if command.if_not_exists:
                return None
            raise CatalogError(
                f"schema '{command.name}' already exists in database '{db.name}'"
            )

        owner = self._user(user)
        schema = SchemaMetadata(
            database_id=db.id,
            name=command.name,
            owner_oid=owner.oid if owner is not None else 0,
        )
        db.add_schema(schema)
        self._apply_default_privileges(db, schema, schema, "schema", user)

        self._persist()
        return None

    def _create_table(
        self,
        command: CreateTable,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Create an empty managed table from a basic CREATE TABLE DDL."""
        db, schema, table_name = self._table_scope(
            command.parts, database_hint
        )
        existing = lookup_name(schema.tables, table_name)
        if existing is not None:
            if command.if_not_exists:
                return None
            raise CatalogError(
                f"table '{schema.name}.{table_name}' already exists"
            )
        self._authorize(user, ("CREATE",), db, schema)

        connection = duckdb.connect(":memory:")
        try:
            connection.execute(
                'CREATE TABLE "__mdtp_empty" ('
                + command.columns_sql
                + ")"
            )
            data = connection.execute(
                'SELECT * FROM "__mdtp_empty" WHERE FALSE'
            ).fetch_arrow_table()
            described_columns = connection.execute(
                'DESCRIBE "__mdtp_empty"'
            ).fetchall()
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
                row[0].lower(): str(row[1]) for row in described_columns
            }
            partition_type = column_types.get(column.name.lower(), str(column.type))
            if not is_supported_type(partition_type):
                raise CatalogError(
                    f"partition column '{column.name}' has unsupported type "
                    f"{partition_type}; supported: integer, date, timestamp, text, decimal"
                )
            owner = self._user(user)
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
            self._apply_default_privileges(db, schema, table, "table", user)
            self._persist()
            return None

        self.ingest(
            command.parts,
            data,
            database_hint=database_hint,
            user=user,
            mode="append",
        )
        return None














    def _register_table(
        self,
        command: RegisterTable,
        database_hint: str | None,
        files: list[str] | None = None,
        user: str | None = None,
        columns: list[dict] | None = None,
    ) -> None:
        db, schema, table_name = self._table_scope(command.parts, database_hint)
        self._authorize(user, ("CREATE",), db, schema)

        if lookup_name(schema.tables, table_name) is not None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' is already registered"
            )

        if columns is None:
            try:
                columns = describe_parquet(self._duck, command.location)
            except ParquetFolderError as exc:
                raise CatalogError(str(exc)) from exc

        owner = self._user(user)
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
        self._apply_default_privileges(db, schema, table, "table", user)

        self._persist()
        return None



    def import_duckdb(
        self,
        source_path: str,
        name: str | None = None,
        user: str | None = None,
    ) -> dict:
        """Import a DuckDB database file into a new parquet-backed database."""
        return self.transfer.import_duckdb(source_path, name, user)




















    def _create_view(
        self,
        command: CreateView,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, name = self._table_scope(command.parts, database_hint)

        if lookup_name(schema.tables, name) or lookup_name(schema.views, name):
            raise CatalogError(f"'{schema.name}.{name}' already exists")

        self._authorize(user, ("CREATE",), database, schema)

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

        owner = self._user(user)
        view = ViewMetadata(
            schema_id=schema.id,
            name=name,
            sql=command.sql,
            owner_oid=owner.oid if owner is not None else 0,
        )
        schema.add_view(view)
        self._apply_default_privileges(
            database,
            schema,
            view,
            "table",
            user,
        )

        self._persist()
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
        database, source_schema, name = self._table_scope(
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

        self._require_object_owner(
            user, obj, f"move {command.kind}"
        )
        self._authorize(user, ("CREATE",), database, target_schema)

        old_view_sql = getattr(obj, "sql", None)
        new_view_sql = None
        if command.kind == "view":
            new_view_sql = self._qualify_view_sql(
                obj.sql, database, source_schema
            )

        dependent_views = self._dependent_view_updates(
            database,
            source_schema,
            target_schema,
            name,
        )

        source_folder = None
        target_folder = None
        old_location = getattr(obj, "location", None)
        moved = False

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
                    shutil.move(str(source_folder), str(target_folder))
                except OSError as exc:
                    raise CatalogError(
                        f"cannot move table folder: {exc}"
                    ) from exc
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

            self._persist()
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
                    if moved and target_folder is not None and source_folder is not None:
                        shutil.move(str(target_folder), str(source_folder))
            except Exception:
                log.exception(
                    "catalog: failed to roll back schema move for %s.%s",
                    source_schema.name,
                    name,
                )
            raise CatalogError(
                f"cannot move {command.kind} '{source_schema.name}.{name}': {exc}"
            ) from exc

        log.info(
            "catalog: moved %s %s.%s to schema %s",
            command.kind,
            source_schema.name,
            name,
            target_schema.name,
        )
        return None

    def _truncate_table(
        self,
        command: TruncateTable,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Replace a managed table with an empty parquet file, without a scan."""
        database, schema, name = self._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, name)
        if table is None:
            if command.if_exists:
                return None
            raise CatalogError(f"table '{schema.name}.{name}' does not exist")

        self._authorize(user, ("DELETE",), database, schema, table)
        if table.partition_strategy:
            if is_s3_uri(table.location):
                raise CatalogError("external S3 tables are read-only")
            for partition in table.partitions:
                folder = self._partition_folder(database, schema, table, partition)
                if folder.is_dir():
                    for path in folder.glob("*.parquet"):
                        try:
                            path.unlink()
                        except OSError as exc:
                            raise CatalogError(
                                f"cannot remove partition file '{path}': {exc}"
                            ) from exc
                partition.files = []
                partition.rows = 0
                partition.file_bytes = 0
                self._touch(partition)
            self._touch(table)
            self._persist()
            return None
        if not table.files:
            raise CatalogError(
                "TRUNCATE requires a managed table with a file manifest; "
                "external and S3 tables are read-only"
            )
        if is_s3_uri(table.location):
            raise CatalogError("external S3 tables are read-only")

        folder = Path(
            table.location
            or (Path(database.location) / schema.name / table.name)
        )
        if not folder.is_dir():
            raise CatalogError(f"table folder does not exist: {folder}")

        operation = uuid4().hex[:12]
        staging = folder / ".dml-staging" / f"truncate-{operation}"
        staging.mkdir(parents=True, exist_ok=True)
        new_name = f"truncate-{operation}.parquet"
        staged_path = staging / new_name

        definitions = ", ".join(
            f"{quote_identifier(column.name)} {column.data_type}"
            for column in table.columns
        )
        connection = duckdb.connect(":memory:")
        try:
            connection.execute(
                f"CREATE TABLE __truncate ({definitions})"
            )
            data = connection.execute(
                "SELECT * FROM __truncate WHERE FALSE"
            ).fetch_arrow_table()
            FileStore.write_parquet_atomic(data, staged_path)
            self.replace_table_files(
                command.parts,
                list(table.files),
                [new_name],
                {new_name: staged_path},
                database_hint=database_hint,
                user=user,
                privilege="DELETE",
            )
        finally:
            connection.close()
            shutil.rmtree(staging, ignore_errors=True)
        return None

    def _detach_table(
        self,
        command: DetachTable,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Unregister a managed table and move its whole folder elsewhere."""
        self._require_superuser(user, "DETACH TABLE")
        database, schema, name = self._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, name)
        if table is None:
            raise CatalogError(f"table '{schema.name}.{name}' does not exist")
        if not table.files and not table.partition_strategy:
            raise CatalogError(
                "DETACH requires a managed table with a file manifest"
            )
        if is_s3_uri(table.location):
            raise CatalogError("external S3 tables cannot be moved")

        source = Path(
            table.location
            or (Path(database.location) / schema.name / table.name)
        ).resolve()
        if not source.is_dir():
            raise CatalogError(f"table folder does not exist: {source}")

        raw_target = Path(command.target).expanduser()
        if not raw_target.is_absolute():
            raise CatalogError("DETACH target must be an absolute path")
        target = raw_target.resolve(strict=False)

        for other in Metadata.get().databases.values():
            root = Path(other.location).resolve(strict=False)
            if target == root or root in target.parents:
                raise CatalogError(
                    "DETACH target must not be inside a database folder"
                )
            if target in root.parents:
                raise CatalogError(
                    "DETACH target must not contain a database folder"
                )
        if target == source or source in target.parents:
            raise CatalogError("DETACH target must not be inside the table folder")
        if target.exists():
            raise CatalogError(f"DETACH target already exists: {target}")

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CatalogError(
                f"cannot create DETACH target parent '{target.parent}': {exc}"
            ) from exc

        try:
            shutil.move(str(source), str(target))
        except OSError as exc:
            raise CatalogError(f"cannot move table folder: {exc}") from exc

        try:
            for partition in list(table.partitions):
                self._remove_entity(partition)
            for column in list(table.columns):
                self._remove_entity(column)
            schema.tables.pop(table.name, None)
            self._remove_entity(table)
            self._refresh_identity()
            self._persist()
        except Exception as exc:
            # Do not leave the catalog pointing at a moved folder.
            try:
                shutil.move(str(target), str(source))
            except OSError:
                log.exception(
                    "catalog: DETACH metadata failed and folder rollback failed"
                )
            raise CatalogError(f"cannot remove table metadata: {exc}") from exc

        log.info("catalog: detached table %s.%s.%s to %s", database.name, schema.name, name, target)
        return None

    def _drop(
        self,
        command: Drop,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, name = self._table_scope(command.parts, database_hint)

        if command.kind == "view":
            view = lookup_name(schema.views, name)
            if view is None:
                if command.if_exists:
                    return None
                raise CatalogError(f"view '{schema.name}.{name}' does not exist")

            self._authorize(user, ("DELETE",), database, schema, view)
            schema.views.pop(view.name, None)
            self._remove_entity(view)
            self._refresh_identity()
            self._persist()
            return None

        table = lookup_name(schema.tables, name)
        if table is None:
            if command.if_exists:
                return None
            raise CatalogError(f"table '{schema.name}.{name}' does not exist")

        self._authorize(user, ("DELETE",), database, schema, table)

        for partition in list(table.partitions):
            self._remove_entity(partition)
        for column in list(table.columns):
            self._remove_entity(column)

        schema.tables.pop(table.name, None)
        self._remove_entity(table)
        self._remove_data(table)

        self._refresh_identity()
        self._persist()
        return None

    def _remove_data(self, table) -> None:
        """Delete managed table files; leave an external folder untouched."""
        if not (table.files or table.partition_strategy) or not table.location:
            return
        if is_s3_uri(table.location):
            # Managed S3 is not implemented; never try to unlink remote objects.
            return

        folder = Path(table.location)
        if not folder.is_dir():
            return

        if table.partition_strategy:
            shutil.rmtree(folder, ignore_errors=True)
            return

        for path in folder.glob("*.parquet"):
            try:
                path.unlink()
            except OSError as exc:
                log.warning("catalog: cannot remove %s: %s", path, exc)

        try:
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass

    def table_exists(
        self,
        parts: list[str],
        database_hint: str | None = None,
    ) -> bool:
        """Whether a permanent table is registered in the catalog."""
        with self._lock:
            _, schema, table_name = self._table_scope(parts, database_hint)
            return lookup_name(schema.tables, table_name) is not None

    def check_create_access(
        self,
        parts: list[str],
        database_hint: str | None = None,
        user: str | None = None,
    ) -> None:
        """Check CREATE on the target schema before running the source query."""
        with self._lock:
            database, schema, _ = self._table_scope(parts, database_hint)
            self._authorize(user, ("CREATE",), database, schema)











    def _table_scope(self, parts: list[str], database_hint: str | None):
        """[db.][schema.]table -> (database, schema, table_name)."""
        md = Metadata.get()

        if len(parts) == 3:
            db_name, schema_name, table_name = parts
            db = md.get_database(db_name)
            if db is None:
                raise CatalogError(f"database '{db_name}' not found")
        elif len(parts) == 2:
            schema_name, table_name = parts
            db = self._database(database_hint)
        elif len(parts) == 1:
            schema_name, table_name = self.default_schema, parts[0]
            db = self._database(database_hint)
        else:
            raise CatalogError(
                "expected name, schema.name or db.schema.name"
            )

        schema = lookup_name(db.schemas, schema_name)
        if schema is None:
            raise CatalogError(
                f"schema '{schema_name}' not found in database '{db.name}'"
            )

        return db, schema, table_name

    # --- SHOW -------------------------------------------------------------

    def _show_databases(self) -> pa.Table:
        names = sorted(Metadata.get().databases)
        return pa.table({"database_name": pa.array(names, type=pa.string())})

    def _show_schemas(self, database_hint: str | None) -> pa.Table:
        db = self._database(database_hint)
        names = sorted(db.schemas)
        return pa.table({"schema_name": pa.array(names, type=pa.string())})

    def _show_tables(
        self,
        database_hint: str | None,
        user: str | None = None,
    ) -> pa.Table:
        db = self._database(database_hint)

        schema = db.schemas.get(self.default_schema)
        if schema is None:
            schema = next(iter(db.schemas.values()), None)

        if schema is None:
            names = []
        elif user is None:
            names = sorted(schema.tables)
        else:
            checker = PermissionChecker(Metadata.get(), user)
            names = []
            for table in schema.tables.values():
                try:
                    checker.check_select(db, schema, table)
                except RewriteError:
                    continue
                names.append(table.name)
            names.sort()

        return pa.table({"table_name": pa.array(names, type=pa.string())})

    # --- helpers ----------------------------------------------------------

    def _database(self, hint: str | None) -> DatabaseMetadata:
        md = Metadata.get()

        if not md.databases:
            raise CatalogError("no databases yet; run CREATE DATABASE first")

        if hint and hint in md.databases:
            return md.databases[hint]

        if self.default_database and self.default_database in md.databases:
            return md.databases[self.default_database]

        if len(md.databases) == 1:
            return next(iter(md.databases.values()))

        raise CatalogError(
            "no database selected; connect with database=<name> "
            f"(available: {', '.join(sorted(md.databases))})"
        )

    def _requester_oids(self, *args, **kwargs):
        return self.permissions._requester_oids(*args, **kwargs)

    def _require_owner_or_superuser(self, *args, **kwargs):
        return self.permissions._require_owner_or_superuser(*args, **kwargs)

    def _principal(self, *args, **kwargs):
        return self.permissions._principal(*args, **kwargs)

    def _alter_owner(self, *args, **kwargs):
        return self.permissions._alter_owner(*args, **kwargs)

    def _reassign_owned(self, *args, **kwargs):
        return self.permissions._reassign_owned(*args, **kwargs)

    def _grant(self, *args, **kwargs):
        return self.permissions._grant(*args, **kwargs)

    def _role(self, *args, **kwargs):
        return self.permissions._role(*args, **kwargs)

    def _grantee(self, *args, **kwargs):
        return self.permissions._grantee(*args, **kwargs)

    def _role_name(self, *args, **kwargs):
        return self.permissions._role_name(*args, **kwargs)

    @_synchronized
    def create_role(self, *args, **kwargs):
        return self.permissions.create_role(*args, **kwargs)

    @_synchronized
    def drop_role(self, *args, **kwargs):
        return self.permissions.drop_role(*args, **kwargs)

    @_synchronized
    def grant_role(self, *args, **kwargs):
        return self.permissions.grant_role(*args, **kwargs)

    @_synchronized
    def revoke_role(self, *args, **kwargs):
        return self.permissions.revoke_role(*args, **kwargs)

    def _user(self, *args, **kwargs):
        return self.permissions._user(*args, **kwargs)

    @_synchronized
    def _alter_default_privileges(self, *args, **kwargs):
        return self.permissions._alter_default_privileges(*args, **kwargs)

    def _apply_default_privileges(self, *args, **kwargs):
        return self.permissions._apply_default_privileges(*args, **kwargs)

    def _grant_target(self, *args, **kwargs):
        return self.permissions._grant_target(*args, **kwargs)

    def _require_superuser(self, *args, **kwargs):
        return self.permissions._require_superuser(*args, **kwargs)

    def _authorize(self, *args, **kwargs):
        return self.permissions._authorize(*args, **kwargs)

    def _require_object_owner(self, *args, **kwargs):
        return self.permissions._require_object_owner(*args, **kwargs)

    def _partition_table(self, *args, **kwargs):
        return self.partitions._partition_table(*args, **kwargs)

    def _partition_column_type(self, *args, **kwargs):
        return self.partitions._partition_column_type(*args, **kwargs)

    def _partition_folder(self, *args, **kwargs):
        return self.partitions._partition_folder(*args, **kwargs)

    def _partition_lease_key(self, *args, **kwargs):
        return self.partitions._partition_lease_key(*args, **kwargs)

    def _purge_partition_leases(self, *args, **kwargs):
        return self.partitions._purge_partition_leases(*args, **kwargs)

    def _partition_leased(self, *args, **kwargs):
        return self.partitions._partition_leased(*args, **kwargs)

    def acquire_partition_lease(self, *args, **kwargs):
        return self.partitions.acquire_partition_lease(*args, **kwargs)

    def release_partition_lease(self, *args, **kwargs):
        return self.partitions.release_partition_lease(*args, **kwargs)

    def partition_lease(self, *args, **kwargs):
        return self.partitions.partition_lease(*args, **kwargs)

    def _alter_partition(self, *args, **kwargs):
        return self.partitions._alter_partition(*args, **kwargs)

    def _alter_partition_policy(self, *args, **kwargs):
        return self.partitions._alter_partition_policy(*args, **kwargs)

    def _auto_create_partition(self, *args, **kwargs):
        return self.partitions._auto_create_partition(*args, **kwargs)

    def prune_expired_partitions(self, *args, **kwargs):
        return self.partitions.prune_expired_partitions(*args, **kwargs)

    def _ingest_partitioned(self, *args, **kwargs):
        return self.partitions._ingest_partitioned(*args, **kwargs)

    @_synchronized
    def replace_partition_files(self, *args, **kwargs):
        return self.partitions.replace_partition_files(*args, **kwargs)

    def apply_partition_compaction(self, *args, **kwargs):
        return self.partitions.apply_partition_compaction(*args, **kwargs)

    @_synchronized
    def begin_promotion(self, *args, **kwargs):
        return self.writes.begin_promotion(*args, **kwargs)

    @_synchronized
    def promote(self, *args, **kwargs):
        return self.writes.promote(*args, **kwargs)

    @_synchronized
    def finish_promotion(self, *args, **kwargs):
        return self.writes.finish_promotion(*args, **kwargs)

    @_synchronized
    def ingest(self, *args, **kwargs):
        return self.writes.ingest(*args, **kwargs)

    @_synchronized
    def replace_table_data(self, *args, **kwargs):
        return self.writes.replace_table_data(*args, **kwargs)

    @_synchronized
    def replace_table_files(self, *args, **kwargs):
        return self.writes.replace_table_files(*args, **kwargs)

    @_synchronized
    def apply_compaction(self, *args, **kwargs):
        return self.writes.apply_compaction(*args, **kwargs)

    def _persist(self) -> None:
        # Keep flat identity/grant lists in sync with objects created by
        # nested helpers (for example default privileges applied to a new
        # table). This is cheap: it does not traverse databases/tables.
        self._refresh_identity()
        self.repository.save_changes()
        self.publish()

    def _refresh_identity(self) -> None:
        """Refresh flat user/role/grant lists after a targeted change."""
        metadata = Metadata.get()
        catalog = MetadataObject.catalog
        if catalog is None:
            return
        metadata.users = catalog.get_all(UserMetadata)
        metadata.roles = catalog.get_all(RoleMetadata)
        metadata.role_users = catalog.get_all(RoleUserMetadata)
        metadata.grants = catalog.get_all(GrantMetadata)
        metadata.default_privileges = catalog.get_all(
            DefaultPrivilegeMetadata
        )

    def _touch(self, obj) -> None:
        """Mark an object dirty after an in-place list/dict mutation."""
        catalog = MetadataObject.catalog
        if catalog is not None:
            catalog.mark_dirty(obj)

    def _remove_entity(self, obj) -> None:
        """Remove an entity from the in-memory catalog and mark it deleted."""
        catalog = MetadataObject.catalog
        if catalog is not None:
            catalog.remove(obj)
