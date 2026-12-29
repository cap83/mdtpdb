# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Catalog operations: creating databases and schemas, registering parquet
tables, inspecting state.

They live in the parent process, which owns the DuckDB catalog. Sessions see
changes through the metadata snapshot published after every
operation.
"""

import functools
import json
from uuid import uuid4

import duckdb
import pyarrow as pa

from mdtpdb.catalog.operations.bootstrap import CatalogBootstrapService
from mdtpdb.catalog.operations.ddl import CatalogDDLService
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.operations.identity import CatalogIdentityService
from mdtpdb.catalog.operations.lifecycle import CatalogLifecycleService
from mdtpdb.catalog.api.lock import CatalogLock
from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.catalog.persistence.move_journal import CatalogMoveJournal
from mdtpdb.catalog.persistence.orphans import sweep_orphans
from mdtpdb.catalog.operations.partitions import CatalogPartitionService
from mdtpdb.catalog.operations.permissions import CatalogPermissionsService
from mdtpdb.catalog.operations.enums import CatalogEnumTypeService
from mdtpdb.catalog.operations.scripting import CatalogScriptingService
from mdtpdb.catalog.operations.transfer import CatalogTransferService
from mdtpdb.catalog.operations.writes import CatalogWriteService
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
)
from mdtpdb.sql.text import lookup_name

from mdtpdb.catalog.api.commands import (
    AlterDefaultPrivileges,
    AlterEnumTypeAddValue,
    AlterObjectSchema,
    AlterObjectRename,
    AlterOwner,
    AlterPartition,
    AlterPartitionPolicy,
    CreateDatabase,
    CreateEnumType,
    PartitionTable,
    CreateSchema,
    CreateTable,
    CreateView,
    DetachTable,
    Drop,
    DropEnumType,
    Grant,
    RegisterTable,
    ReassignOwned,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    TruncateTable,
)
from mdtpdb.catalog.metadata.model import (
    DEFAULT_SCHEMA,
    ColumnMetadata,
    DatabaseMetadata,
    DefaultPrivilegeMetadata,
    EnumTypeMetadata,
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
from mdtpdb.catalog.partitioning import (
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
from mdtpdb.sql.readonly import read_only_error
from mdtpdb.sql.rewrite import (
    PermissionChecker,
    RewriteError,
    SessionContext,
    rewrite_sql,
)


def _synchronized(method):
    """Serialize metadata mutations on the single catalog lock."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            self._raise_if_degraded()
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
        parquet_compression: str = DEFAULT_PARQUET_COMPRESSION,
        read_only: bool = False,
    ) -> None:
        self.repository = repository
        self.publish = publish
        self.default_database = default_database
        self.default_schema = default_schema
        self.parquet_compression = normalize_parquet_compression(
            parquet_compression
        )
        self.read_only = bool(read_only)

        self._lock = CatalogLock()
        self._degraded_reason: str | None = None
        self._reader_leases: dict[str, dict] = {}
        self._duck = duckdb.connect(":memory:")
        self.transfer = CatalogTransferService(self)
        self.bootstrap_service = CatalogBootstrapService(self)
        self.identity = CatalogIdentityService(self)
        self.permissions = CatalogPermissionsService(self)
        self.partitions = CatalogPartitionService(self)
        self.enums = CatalogEnumTypeService(self)
        self.writes = CatalogWriteService(self)
        self.ddl = CatalogDDLService(self)
        self.scripting = CatalogScriptingService(self)
        self.lifecycle = CatalogLifecycleService(self)
        self.moves = CatalogMoveJournal(self.repository)

    def lock_snapshot(self) -> dict:
        """Owner/waiters for mdp.sessions diagnostics."""
        return self._lock.snapshot()

    @_synchronized
    def sweep_orphans(self) -> dict:
        """Startup cleanup of manifest-unreferenced managed files."""
        self._ensure_writable("orphan cleanup")
        return sweep_orphans(Metadata.get())

    @property
    def degraded_reason(self) -> str | None:
        """Why the catalog is fail-stopped, or ``None`` when healthy."""
        return self._degraded_reason

    def _ensure_writable(self, action: str = "writes") -> None:
        if self.read_only:
            raise read_only_error(action)

    def is_read_only(self) -> bool:
        return self.read_only

    def set_read_only(self, value: bool) -> bool:
        with self._lock:
            self.read_only = bool(value)
            return self.read_only

    def _raise_if_degraded(self) -> None:
        if self._degraded_reason:
            raise CatalogError(
                "catalog service is degraded; restart required: "
                f"{self._degraded_reason}"
            )

    @_synchronized
    def acquire_reader_lease(
        self,
        version: int | None = None,
        owner: str | None = None,
    ) -> dict:
        """Pin a catalog version while a query reads its manifest files."""
        current = int(self.repository.current_version())
        lease_version = current if version is None else int(version)
        token = uuid4().hex
        self._reader_leases[token] = {
            "version": lease_version,
            "owner": owner,
        }
        return {"token": token, "version": lease_version}

    def release_reader_lease(self, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            return self._reader_leases.pop(token, None) is not None

    def has_active_readers_below(self, version: int) -> bool:
        target = int(version)
        with self._lock:
            return any(
                lease["version"] < target
                for lease in self._reader_leases.values()
            )

    def has_active_readers(self) -> bool:
        with self._lock:
            return bool(self._reader_leases)

    def can_delete_data(self) -> bool:
        """Whether no active reader lease predates the current version."""
        with self._lock:
            current = int(self.repository.current_version())
            return not any(
                lease["version"] < current
                for lease in self._reader_leases.values()
            )

    def assert_no_active_readers(self, operation: str) -> None:
        if self.has_active_readers():
            raise CatalogError(
                f"{operation} is blocked by active readers; retry later"
            )

    def find_request(self, request_id: str | None) -> dict | None:
        """Return a durably recorded idempotent result, if present."""
        if not request_id:
            return None
        with self._lock:
            row = self.repository.get_request(request_id)
        if row is None or row.get("status") != "committed" or not row.get("result"):
            return None
        try:
            return json.loads(row["result"])
        except (TypeError, ValueError):
            log.warning(
                "catalog: invalid idempotency result for %s",
                request_id,
            )
            return None

    def claim_request(
        self,
        request_id: str | None,
        kind: str,
    ) -> dict | None:
        """Reserve a request id, returning a committed replay result if any."""
        if not request_id:
            return None
        with self._lock:
            row = self.repository.claim_request(request_id, kind)
        if row is None:
            return None
        if row.get("status") == "in_progress":
            raise CatalogError(
                f"request_id {request_id!r} is already in progress"
            )
        if row.get("result"):
            try:
                return json.loads(row["result"])
            except (TypeError, ValueError):
                log.warning(
                    "catalog: invalid idempotency result for %s",
                    request_id,
                )
        return None

    def release_request(self, request_id: str | None) -> None:
        if not request_id:
            return
        with self._lock:
            self.repository.release_request(request_id)

    def record_request(
        self,
        request_id: str | None,
        kind: str,
        result: dict,
    ) -> None:
        """Remember the result of an idempotent ingest/CTAS request."""
        if not request_id:
            return
        with self._lock:
            self.repository.save_request(
                request_id,
                kind,
                json.dumps(result, ensure_ascii=False, default=str),
            )

    def write_lock(self):
        """Short-lived catalog write lock for metadata writers."""
        return self._lock

    def current_version(self) -> int:
        return self.repository.current_version()

    def change_log_after(self, version: int) -> list[tuple[int, dict]]:
        return self.repository.change_log_after(version)

    def last_change_at(self):
        with self._lock:
            return self.repository.last_change_at()

    def metadata_snapshot(self) -> dict:
        """Encoded full catalog snapshot for a read-only client replica."""
        return encode_metadata(Metadata.get())

    @_synchronized
    def get_ddl(
        self,
        object_name: str,
        *,
        database_hint: str | None = None,
        schema_hint: str | None = None,
        user: str | None = None,
    ) -> str:
        """Generate executable DDL for a catalog table or view."""
        return self.scripting.get_ddl(
            object_name,
            database_hint=database_hint,
            schema_hint=schema_hint,
            user=user,
        )

    def users_configured(self) -> bool:
        return self.identity.users_configured()

    def is_superuser(self, user: str | None) -> bool:
        return self.identity.is_superuser(user)

    def user_must_change_password(self, user: str | None) -> bool:
        return self.identity.user_must_change_password(user)

    def create_user(self, *args, **kwargs) -> dict:
        self._ensure_writable("user management")
        return self.identity.create_user(*args, **kwargs)

    def change_password(self, *args, **kwargs) -> dict:
        self._ensure_writable("password changes")
        return self.identity.change_password(*args, **kwargs)

    def authenticate(self, user: str, password: str) -> bool:
        return self.identity.authenticate(user, password)

    def bootstrap(self, *args, **kwargs) -> dict:
        self._ensure_writable("catalog bootstrap")
        return self.bootstrap_service.bootstrap(*args, **kwargs)

    # --- backup -----------------------------------------------------------


    def backup_metadata(
        self,
        target,
        metadata_db: str | None = None,
        database: str | None = None,
    ) -> dict:
        """Copy the live catalog to a standalone DuckDB file."""
        self._ensure_writable("metadata backup")
        return self.transfer.backup_metadata(
            target,
            metadata_db,
            database=database,
        )

    # --- entry point ------------------------------------------------------

    @_synchronized
    def execute(
        self,
        command,
        database_hint: str | None = None,
        user: str | None = None,
    ) -> pa.Table | None:
        with self._lock:
            if self.read_only and not isinstance(
                command,
                (ShowDatabases, ShowSchemas, ShowTables),
            ):
                raise read_only_error("catalog changes")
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
            if isinstance(command, CreateEnumType):
                return self.enums.create(command, database_hint, user)
            if isinstance(command, DropEnumType):
                return self.enums.drop(command, database_hint, user)
            if isinstance(command, AlterEnumTypeAddValue):
                return self.enums.add_value(command, database_hint, user)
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
            if isinstance(command, AlterObjectRename):
                return self._alter_object_rename(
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
        self._ensure_writable("DuckDB import")
        return self.transfer.import_duckdb(source_path, name, user)





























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
    def drop_user(self, *args, **kwargs):
        return self.permissions.drop_user(*args, **kwargs)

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
        self._ensure_writable("prune_expired_partitions")
        return self.partitions.prune_expired_partitions(*args, **kwargs)

    def _ingest_partitioned(self, *args, **kwargs):
        return self.partitions._ingest_partitioned(*args, **kwargs)

    @_synchronized
    def commit_partitioned_ingest(self, *args, **kwargs):
        self._ensure_writable("commit_partitioned_ingest")
        return self.partitions.commit_partitioned_ingest(*args, **kwargs)

    @_synchronized
    def replace_partition_files(self, *args, **kwargs):
        self._ensure_writable("replace_partition_files")
        return self.partitions.replace_partition_files(*args, **kwargs)

    def apply_partition_compaction(self, *args, **kwargs):
        self._ensure_writable("apply_partition_compaction")
        return self.partitions.apply_partition_compaction(*args, **kwargs)

    @_synchronized
    def begin_promotion(self, *args, **kwargs):
        self._ensure_writable("begin_promotion")
        return self.writes.begin_promotion(*args, **kwargs)

    @_synchronized
    def promote(self, *args, **kwargs):
        self._ensure_writable("promote")
        return self.writes.promote(*args, **kwargs)

    @_synchronized
    def finish_promotion(self, *args, **kwargs):
        self._ensure_writable("finish_promotion")
        return self.writes.finish_promotion(*args, **kwargs)

    @_synchronized
    def ingest(self, *args, **kwargs):
        self._ensure_writable("ingest")
        return self.writes.ingest(*args, **kwargs)

    @_synchronized
    def prepare_ingest(self, *args, **kwargs):
        self._ensure_writable("prepare_ingest")
        return self.writes.prepare_ingest(*args, **kwargs)

    @_synchronized
    def commit_ingest(self, *args, **kwargs):
        self._ensure_writable("commit_ingest")
        return self.writes.commit_ingest(*args, **kwargs)

    @_synchronized
    def replace_table_data(self, *args, **kwargs):
        self._ensure_writable("replace_table_data")
        return self.writes.replace_table_data(*args, **kwargs)

    @_synchronized
    def replace_table_files(self, *args, **kwargs):
        self._ensure_writable("replace_table_files")
        return self.writes.replace_table_files(*args, **kwargs)

    @_synchronized
    def apply_compaction(self, *args, **kwargs):
        self._ensure_writable("apply_compaction")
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

    def _alter_object_rename(self, *args, **kwargs):
        return self.ddl._alter_object_rename(*args, **kwargs)

    def _truncate_table(self, *args, **kwargs):
        return self.lifecycle._truncate_table(*args, **kwargs)

    def _detach_table(self, *args, **kwargs):
        return self.lifecycle._detach_table(*args, **kwargs)

    def _drop(self, *args, **kwargs):
        return self.lifecycle._drop(*args, **kwargs)

    def _remove_data(self, *args, **kwargs):
        return self.lifecycle._remove_data(*args, **kwargs)

    def apply_replication_changeset(
        self,
        version: int,
        payload: dict,
    ) -> dict:
        """Apply one primary change set at its exact version.

        This is the only catalog write path available on a read-only replica.
        The catalog is reloaded after the transaction so the nested metadata
        tree always matches the persisted flat entities.
        """
        with self._lock:
            self._raise_if_degraded()
            try:
                applied = self.repository.apply_replication_changeset(
                    int(version),
                    payload,
                )
            except Exception:
                self._recover_after_commit_failure()
                raise
            try:
                self.repository.load()
            except Exception as exc:
                self._degraded_reason = f"replication reload failed: {exc}"
                log.exception(
                    "catalog: reload after replicated change set failed"
                )
                raise
            self.publish()
            return {"version": int(applied), "applied": True}

    def _commit_changes(self, *, finish_move_id: str | None = None) -> int | None:
        self._ensure_writable("catalog changes")
        self._raise_if_degraded()
        try:
            version = self.repository.save_changes(
                finish_move_id=finish_move_id
            )
        except Exception:
            self._recover_after_commit_failure()
            raise
        if version is not None or finish_move_id is not None:
            checkpoint = getattr(self.repository, "checkpoint", None)
            if checkpoint is not None:
                try:
                    checkpoint()
                except Exception as exc:
                    self._degraded_reason = f"catalog checkpoint failed: {exc}"
                    log.exception(
                        "catalog: checkpoint failed; service degraded"
                    )
                    raise CatalogError(
                        "catalog checkpoint failed; restart required"
                    ) from exc
        return version

    def _recover_after_commit_failure(self) -> None:
        """Reload in-memory metadata after a failed repository commit.

        The DuckDB transaction rolled back, so the repository is the source of
        truth. If that reload also fails, stop writes instead of continuing
        with a divergent metadata graph.
        """
        log.warning(
            "catalog: commit failed; reloading metadata from durable catalog"
        )
        try:
            self.repository.load()
        except Exception as exc:
            self._degraded_reason = f"metadata reload failed: {exc}"
            log.exception(
                "catalog: metadata reload failed; service degraded"
            )

    def _persist(self) -> None:
        # Keep flat identity/grant lists in sync with objects created by
        # nested helpers (for example default privileges applied to a new
        # table). This is cheap: it does not traverse databases/tables.
        self._refresh_identity()
        self._commit_changes()
        self.publish()

    def _commit_move_changes(self, finish_move_id: str) -> None:
        """Commit metadata and finish a move intent atomically.

        Publication is intentionally left to the caller: if it fails after
        the database commit, the move is already committed and must not be
        rolled back on disk.
        """
        self._refresh_identity()
        self._commit_changes(finish_move_id=finish_move_id)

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
        metadata.enum_types = catalog.get_all(EnumTypeMetadata)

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
