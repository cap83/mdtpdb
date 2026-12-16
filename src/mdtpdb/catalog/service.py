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

from mdtpdb.catalog.ddl import CatalogDDLService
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
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    RewriteError,
    SessionContext,
    rewrite_sql,
)
from mdtpdb.storage.files import FileStore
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
        self.ddl = CatalogDDLService(self)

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




















    def import_duckdb(
        self,
        source_path: str,
        name: str | None = None,
        user: str | None = None,
    ) -> dict:
        """Import a DuckDB database file into a new parquet-backed database."""
        return self.transfer.import_duckdb(source_path, name, user)

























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

    def _create_database(self, *args, **kwargs):
        return self.ddl._create_database(*args, **kwargs)

    def _create_schema(self, *args, **kwargs):
        return self.ddl._create_schema(*args, **kwargs)

    def _create_table(self, *args, **kwargs):
        return self.ddl._create_table(*args, **kwargs)

    def _register_table(self, *args, **kwargs):
        return self.ddl._register_table(*args, **kwargs)

    def _create_view(self, *args, **kwargs):
        return self.ddl._create_view(*args, **kwargs)

    def _qualify_view_sql(self, *args, **kwargs):
        return self.ddl._qualify_view_sql(*args, **kwargs)

    def _dependent_view_updates(self, *args, **kwargs):
        return self.ddl._dependent_view_updates(*args, **kwargs)

    def _alter_object_schema(self, *args, **kwargs):
        return self.ddl._alter_object_schema(*args, **kwargs)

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
