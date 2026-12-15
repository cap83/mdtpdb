"""
Catalog operations: creating databases and schemas, registering parquet
tables, inspecting state.

They live in the parent process, which owns the DuckDB catalog. Sessions see
changes through the snapshot (`MetadataStore`) published after every
operation.
"""

import functools
import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import sqlglot
from sqlglot import exp

from mdtpdb.catalog.lock import CatalogLock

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
from mdtpdb.storage.folder_parquet import ParquetFolderError, describe_parquet
from mdtpdb.storage.s3 import is_s3_uri


class CatalogError(Exception):
    """The catalog operation is impossible: object exists/does not, bad path, etc."""


def _lookup(mapping: dict, name: str):
    """Name lookup: exact match first, then case-insensitive."""
    if name in mapping:
        return mapping[name]

    lowered = name.lower()
    for key, value in mapping.items():
        if key.lower() == lowered:
            return value
    return None


def _sql_literal(value) -> str:
    """Quote a string literal for the catalog connection."""
    return "'" + str(value).replace("'", "''") + "'"


def _sql_identifier(value) -> str:
    """Quote a DuckDB identifier."""
    return '"' + str(value).replace('"', '""') + '"'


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
        self._partition_leases: dict[tuple, dict] = {}

    def lock_snapshot(self) -> dict:
        """Owner/waiters for mdp.sessions diagnostics."""
        return self._lock.snapshot()

    # --- backup -----------------------------------------------------------

    def backup_metadata(
        self,
        target,
        metadata_db: str | None = None,
    ) -> dict:
        """Copy the live catalog to a standalone DuckDB file.

        The catalog connection is copied with DuckDB's logical
        ``COPY FROM DATABASE`` while holding the catalog lock. The target is
        a normal DuckDB database with all ``catalog_*`` tables (users, roles,
        grants, table metadata, views and the schema version), but no parquet
        table data.
        """
        target_path = Path(target).expanduser()
        if not target_path.is_absolute():
            target_path = (Path.cwd() / target_path).resolve()
        else:
            target_path = target_path.resolve()

        if metadata_db and str(metadata_db) != ":memory:":
            source_path = Path(metadata_db).expanduser().resolve()
            if target_path == source_path:
                raise CatalogError("backup target must differ from the catalog path")
            if target_path == Path(f"{source_path}.wal"):
                raise CatalogError("backup target must not be the catalog WAL")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        if target_path.exists():
            raise CatalogError(f"backup target already exists: {target_path}")

        temp_path = target_path.with_name(
            f".{target_path.name}.{uuid4().hex[:12]}.tmp"
        )
        if temp_path.exists():
            temp_path.unlink()

        with self._lock:
            connection = self.repository.con
            source = connection.execute(
                "SELECT current_database()"
            ).fetchone()[0]
            alias = f"_mdp_backup_{uuid4().hex[:12]}"

            try:
                connection.execute(
                    f"ATTACH {_sql_literal(temp_path)} AS {_sql_identifier(alias)}"
                )
                try:
                    connection.execute(
                        "COPY FROM DATABASE "
                        f"{_sql_identifier(source)} "
                        f"TO {_sql_identifier(alias)}"
                    )
                finally:
                    try:
                        connection.execute(
                            f"DETACH {_sql_identifier(alias)}"
                        )
                    except Exception:
                        # Keep the original failure; the temporary file is
                        # removed below.
                        pass
            except Exception:
                temp_path.unlink(missing_ok=True)
                raise

        try:
            os.replace(temp_path, target_path)
            try:
                os.chmod(target_path, 0o600)
            except OSError:
                # chmod is advisory on Windows; the file is still usable.
                pass
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise

        return {
            "path": str(target_path),
            "size_bytes": target_path.stat().st_size,
            "source_database": str(source),
        }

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
        existing = _lookup(schema.tables, table_name)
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

    def _partition_table(
        self,
        command: PartitionTable,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Rewrite an unpartitioned managed table into monthly/daily partitions.

        The copy is written to a staging directory first.  Only after every
        partition file is complete is the catalog switched to the partitioned
        layout; on failure the old flat manifest remains valid.
        """
        database, schema, table_name = self._table_scope(
            command.parts, database_hint
        )
        table = _lookup(schema.tables, table_name)
        if table is None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' does not exist"
            )
        self._require_object_owner(user, table, "partition table")
        if table.partition_strategy:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' is already partitioned"
            )
        if command.strategy != "range":
            raise CatalogError("in-place partitioning supports RANGE only")
        if not table.files:
            raise CatalogError(
                "in-place partitioning requires a managed table with files"
            )
        if is_s3_uri(str(table.location or "")):
            raise CatalogError("external S3 tables cannot be repartitioned")
        column = next(
            (
                item
                for item in table.columns
                if item.name.lower() == command.column.lower()
            ),
            None,
        )
        if column is None:
            raise CatalogError(
                f"partition column '{command.column}' does not exist"
            )
        dtype = type_name(column.data_type)
        if dtype not in DATE_TYPES | TIMESTAMP_TYPES:
            raise CatalogError(
                "in-place RANGE partitioning supports DATE and TIMESTAMP columns"
            )
        try:
            parse_interval(command.interval)
        except ValueError as exc:
            raise CatalogError(str(exc)) from exc
        table.partition_interval = command.interval

        folder = Path(
            table.location
            or (Path(database.location) / schema.name / table.name)
        ).resolve()
        old_files = list(table.files)
        source_paths = [folder / name for name in old_files]
        missing = [str(path) for path in source_paths if not path.is_file()]
        if missing:
            raise CatalogError(
                "table files are missing: " + ", ".join(missing[:3])
            )

        key_sql = _sql_identifier(column.name)
        source_list = ", ".join(
            exp.Literal.string(str(path)).sql(dialect=MdtpDuckDB)
            for path in source_paths
        )
        read_sql = f"read_parquet([{source_list}])"
        connection = duckdb.connect(":memory:")
        token = uuid4().hex[:12]
        staging_parent = folder / f".repartition-{token}"
        staging = staging_parent / "files"
        try:
            minimum, maximum, nulls = connection.execute(
                f"SELECT min({key_sql}), max({key_sql}), "
                f"count(*) FILTER (WHERE {key_sql} IS NULL) FROM {read_sql}"
            ).fetchone()
            if nulls:
                raise CatalogError(
                    "partition key contains NULL values; clean them before "
                    "partitioning"
                )
            try:
                plan = partition_plan(
                    minimum,
                    maximum,
                    column.data_type,
                    command.interval,
                )
            except ValueError as exc:
                raise CatalogError(str(exc)) from exc

            staging_parent.mkdir(parents=True, exist_ok=False)
            new_partitions = []
            format_sql = (
                "strftime({key}, '%Y-%m')"
                if parse_interval(command.interval)[1] == "month"
                else "strftime({key}, '%Y-%m-%d')"
            ).format(key=key_sql)
            if plan:
                connection.execute(
                    f"COPY (SELECT *, {format_sql} AS \"__mdp_partition\" "
                    f"FROM {read_sql}) TO "
                    f"{exp.Literal.string(str(staging)).sql(dialect=MdtpDuckDB)} "
                    "(FORMAT PARQUET, PARTITION_BY (__mdp_partition))"
                )
                for entry in plan:
                    partition = PartitionMetadata(
                        table_id=table.id,
                        name=entry["name"],
                        lower=entry["lower"],
                        upper=entry["upper"],
                        directory=f"partitions/{entry['name']}",
                        state="active",
                    )
                    partition_folder = folder / partition.directory
                    partition_folder.mkdir(parents=True, exist_ok=True)
                    staged_folder = staging / f"__mdp_partition={entry['label']}"
                    index = 0
                    if staged_folder.is_dir():
                        for staged_file in sorted(staged_folder.glob("*.parquet")):
                            final_name = (
                                f"part-{token}-{entry['name']}-{index}.parquet"
                            )
                            final_path = partition_folder / final_name
                            temporary = final_path.with_suffix(".parquet.tmp")
                            export_sql = (
                                f"SELECT * EXCLUDE (\"__mdp_partition\") "
                                f"FROM read_parquet("
                                f"{exp.Literal.string(str(staged_file)).sql(dialect=MdtpDuckDB)})"
                            )
                            copied = connection.execute(
                                f"COPY ({export_sql}) TO "
                                f"{exp.Literal.string(str(temporary)).sql(dialect=MdtpDuckDB)} "
                                "(FORMAT PARQUET)"
                            ).fetchone()
                            os.replace(temporary, final_path)
                            partition.files.append(final_name)
                            partition.rows += int(copied[0]) if copied else 0
                            partition.file_bytes += final_path.stat().st_size
                            index += 1
                    new_partitions.append(partition)

            table.partition_strategy = "range"
            table.partition_column = column.name
            table.partition_columns = [column.name]
            table.files = []
            for partition in new_partitions:
                table.add_partition(partition)
            self._touch(table)
            self._persist()

            # The flat source files are no longer referenced.  The original
            # source table (if this table was created as a copy) is untouched;
            # readers on an older snapshot may still need these files, so only
            # remove them after the new manifest is published.
            for path in source_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning(
                        "catalog: cannot remove old table file %s: %s", path, exc
                    )
        except Exception:
            shutil.rmtree(staging_parent, ignore_errors=True)
            raise
        finally:
            connection.close()
            shutil.rmtree(staging_parent, ignore_errors=True)

    def _partition_column_type(self, table, strategy: str) -> str:
        column = next(
            (
                item
                for item in table.columns
                if item.name.lower() == (table.partition_column or "").lower()
            ),
            None,
        )
        if column is None:
            raise CatalogError(
                f"partition column '{table.partition_column}' does not exist"
            )
        return column.data_type

    def _partition_folder(self, database, schema, table, partition) -> Path:
        base = Path(
            table.location
            or (Path(database.location) / schema.name / table.name)
        )
        return base / (partition.directory or f"partitions/{partition.name}")

    @staticmethod
    def _partition_lease_key(
        database: str, schema: str, table: str, partition: str
    ) -> tuple:
        return (
            database.lower(),
            schema.lower(),
            table.lower(),
            partition.lower(),
        )

    def _purge_partition_leases(self) -> None:
        now = time.monotonic()
        for key, lease in list(self._partition_leases.items()):
            if lease["expires_at"] <= now:
                self._partition_leases.pop(key, None)

    def _partition_leased(
        self, database: str, schema: str, table: str, partition: str
    ) -> bool:
        self._purge_partition_leases()
        return self._partition_lease_key(
            database, schema, table, partition
        ) in self._partition_leases

    def acquire_partition_lease(
        self,
        database: str,
        schema: str,
        table: str,
        partition: str,
        *,
        owner: str,
        ttl_seconds: float = 3600.0,
    ) -> str:
        """Reserve a partition for an in-flight rewrite/DML operation."""
        key = self._partition_lease_key(database, schema, table, partition)
        with self._lock:
            self._purge_partition_leases()
            current = self._partition_leases.get(key)
            if current is not None and current["owner"] != owner:
                raise CatalogError(
                    f"partition '{schema}.{table}/{partition}' is leased by "
                    f"{current['owner']}"
                )
            token = current["token"] if current is not None else uuid4().hex
            self._partition_leases[key] = {
                "token": token,
                "owner": owner,
                "expires_at": time.monotonic() + ttl_seconds,
                "database": database,
                "schema": schema,
                "table": table,
                "partition": partition,
            }
            return token

    def release_partition_lease(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            for key, lease in list(self._partition_leases.items()):
                if lease["token"] == token:
                    self._partition_leases.pop(key, None)

    @contextmanager
    def partition_lease(
        self,
        database: str,
        schema: str,
        table: str,
        partition: str,
        *,
        owner: str,
        ttl_seconds: float = 3600.0,
    ):
        token = self.acquire_partition_lease(
            database,
            schema,
            table,
            partition,
            owner=owner,
            ttl_seconds=ttl_seconds,
        )
        try:
            yield token
        finally:
            self.release_partition_lease(token)

    def _alter_partition(
        self,
        command: AlterPartition,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, table_name = self._table_scope(
            command.parts, database_hint
        )
        table = _lookup(schema.tables, table_name)
        if table is None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' does not exist"
            )
        self._require_object_owner(user, table, f"{command.action} partition")
        if not table.partition_strategy:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' is not partitioned"
            )
        current = next(
            (
                item
                for item in table.partitions
                if item.name.lower() == command.name.lower()
            ),
            None,
        )

        if command.action == "add":
            if current is not None:
                raise CatalogError(
                    f"partition '{command.name}' already exists"
                )
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", command.name):
                raise CatalogError(
                    "partition name must be a simple SQL identifier"
                )
            data_type = self._partition_column_type(table, table.partition_strategy)
            partition = PartitionMetadata(
                table_id=table.id,
                name=command.name,
                directory=f"partitions/{command.name}",
                state="active",
            )
            strategy = table.partition_strategy
            try:
                if strategy == "range":
                    if command.lower is None or command.upper is None:
                        raise CatalogError(
                            "RANGE partition requires FOR VALUES FROM ... TO ..."
                        )
                    low = normalize_value(command.lower, data_type)
                    high = normalize_value(command.upper, data_type)
                    if low is None or high is None or low >= high:
                        raise CatalogError(
                            "RANGE partition requires lower < upper"
                        )
                    for other in table.partitions:
                        if other.state != "active":
                            continue
                        other_low = normalize_value(other.lower, data_type)
                        other_high = normalize_value(other.upper, data_type)
                        if other_low is None or other_high is None:
                            continue
                        if not (high <= other_low or other_high <= low):
                            raise CatalogError(
                                f"RANGE partition overlaps partition '{other.name}'"
                            )
                    partition.lower = canonical_value(command.lower, data_type)
                    partition.upper = canonical_value(command.upper, data_type)
                elif strategy == "list":
                    if not command.values:
                        raise CatalogError(
                            "LIST partition requires non-empty FOR VALUES IN (...)"
                        )
                    values = []
                    for raw in command.values:
                        value = normalize_value(raw, data_type)
                        if value is None:
                            raise CatalogError("partition key cannot be NULL")
                        values.append(canonical_value(raw, data_type))
                    if len(set(values)) != len(values):
                        raise CatalogError("duplicate value in LIST partition")
                    existing_values = {
                        value
                        for other in table.partitions
                        if other.state == "active"
                        for value in (other.values or [])
                    }
                    duplicate = existing_values.intersection(values)
                    if duplicate:
                        raise CatalogError(
                            "LIST partition value already assigned: "
                            + ", ".join(sorted(duplicate))
                        )
                    partition.values = values
            except CatalogError:
                raise
            except (TypeError, ValueError) as exc:
                raise CatalogError(
                    f"invalid partition value for type {data_type}: {exc}"
                ) from exc

            folder = self._partition_folder(database, schema, table, partition)
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(
                    f"cannot create partition folder '{folder}': {exc}"
                ) from exc
            table.add_partition(partition)
            self._touch(table)
            self._persist()
            return None

        if current is None:
            raise CatalogError(
                f"partition '{command.name}' does not exist in "
                f"'{schema.name}.{table_name}'"
            )
        if command.action in ("drop", "detach", "truncate") and self._partition_leased(
            database.name, schema.name, table.name, current.name
        ):
            raise CatalogError(
                f"partition '{schema.name}.{table_name}/{current.name}' "
                "is leased by an in-flight operation"
            )
        folder = self._partition_folder(database, schema, table, current)

        if command.action == "truncate":
            if folder.is_dir():
                for path in folder.glob("*.parquet"):
                    try:
                        path.unlink()
                    except OSError as exc:
                        raise CatalogError(
                            f"cannot remove partition file '{path}': {exc}"
                        ) from exc
            for name in list(current.files):
                try:
                    (folder / name).unlink(missing_ok=True)
                except OSError:
                    pass
            current.files = []
            current.rows = 0
            current.file_bytes = 0
            self._touch(current)
            self._touch(table)
            self._persist()
            return None

        if command.action == "detach":
            if not command.target:
                raise CatalogError("DETACH PARTITION requires TO '<path>'")
            raw_target = Path(command.target).expanduser()
            if not raw_target.is_absolute():
                raise CatalogError("DETACH PARTITION target must be an absolute path")
            target = raw_target.resolve(strict=False)
            for other in Metadata.get().databases.values():
                root = Path(other.location).resolve(strict=False)
                if target == root or root in target.parents:
                    raise CatalogError(
                        "DETACH PARTITION target must not be inside a database folder"
                    )
                if target in root.parents:
                    raise CatalogError(
                        "DETACH PARTITION target must not contain a database folder"
                    )
            if target.exists():
                raise CatalogError(f"DETACH PARTITION target already exists: {target}")
            if folder.is_dir():
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(folder), str(target))
                except OSError as exc:
                    raise CatalogError(f"cannot move partition folder: {exc}") from exc

        if command.action in ("drop", "detach"):
            if folder.is_dir():
                try:
                    shutil.rmtree(folder)
                except OSError as exc:
                    log.warning("catalog: cannot remove partition folder %s: %s", folder, exc)
            table.partitions.remove(current)
            self._remove_entity(current)
            self._touch(table)
            self._persist()
            return None

        raise CatalogError(f"unsupported partition action '{command.action}'")

    def _alter_partition_policy(
        self,
        command: AlterPartitionPolicy,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, table_name = self._table_scope(
            command.parts, database_hint
        )
        table = _lookup(schema.tables, table_name)
        if table is None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' does not exist"
            )
        self._require_object_owner(user, table, "partition policy")
        if not table.partition_strategy:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' is not partitioned"
            )
        if table.partition_strategy != "range":
            raise CatalogError(
                "partition interval/retention policy supports RANGE only"
            )
        data_type = self._partition_column_type(
            table, table.partition_strategy
        )
        if type_name(data_type) not in DATE_TYPES | TIMESTAMP_TYPES:
            raise CatalogError(
                "partition interval/retention policy supports DATE and "
                "TIMESTAMP columns"
            )
        if command.interval is not None:
            try:
                parse_interval(command.interval)
            except ValueError as exc:
                raise CatalogError(str(exc)) from exc
            table.partition_interval = command.interval
        if command.retention is not None:
            try:
                parse_interval(command.retention)
            except ValueError as exc:
                raise CatalogError(str(exc)) from exc
            table.partition_retention = command.retention
        self._touch(table)
        self._persist()
        return None

    def _auto_create_partition(
        self,
        table,
        database,
        schema,
        data_type: str,
        value,
    ):
        if (
            table.partition_strategy != "range"
            or not table.partition_interval
            or type_name(data_type) not in DATE_TYPES | TIMESTAMP_TYPES
        ):
            return None
        entries = partition_plan(
            value,
            value,
            data_type,
            table.partition_interval,
            max_partitions=1,
        )
        if not entries:
            return None
        entry = entries[0]
        existing = next(
            (
                item
                for item in table.partitions
                if item.name.lower() == entry["name"].lower()
            ),
            None,
        )
        if existing is not None:
            return existing if existing.state == "active" else None
        try:
            low = normalize_value(entry["lower"], data_type)
            high = normalize_value(entry["upper"], data_type)
        except (TypeError, ValueError) as exc:
            raise CatalogError(
                f"invalid auto-partition bounds: {exc}"
            ) from exc
        if low is None or high is None:
            return None
        for other in table.partitions:
            if other.state != "active":
                continue
            other_low = normalize_value(other.lower, data_type)
            other_high = normalize_value(other.upper, data_type)
            if other_low is None or other_high is None:
                continue
            if not (high <= other_low or other_high <= low):
                raise CatalogError(
                    f"auto partition '{entry['name']}' overlaps "
                    f"partition '{other.name}'"
                )
        partition = PartitionMetadata(
            table_id=table.id,
            name=entry["name"],
            directory=f"partitions/{entry['name']}",
            state="active",
            lower=canonical_value(entry["lower"], data_type),
            upper=canonical_value(entry["upper"], data_type),
        )
        table.add_partition(partition)
        folder = self._partition_folder(database, schema, table, partition)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            table.partitions.remove(partition)
            raise CatalogError(
                f"cannot create partition folder '{folder}': {exc}"
            ) from exc
        self._touch(table)
        self._persist()
        log.info(
            "catalog: auto-created partition %s for %s.%s",
            partition.name,
            schema.name,
            table.name,
        )
        return partition

    def prune_expired_partitions(self, now=None) -> dict:
        """Drop RANGE partitions older than their table's retention policy."""
        removed: list[dict] = []
        with self._lock:
            metadata = Metadata.get()
            for database in list(metadata.databases.values()):
                for schema in list(database.schemas.values()):
                    for table in list(schema.tables.values()):
                        if (
                            table.partition_strategy != "range"
                            or not table.partition_retention
                        ):
                            continue
                        data_type = self._partition_column_type(
                            table, table.partition_strategy
                        )
                        try:
                            cutoff = retention_cutoff(
                                table.partition_retention, now
                            )
                            if type_name(data_type) in DATE_TYPES:
                                cutoff_value = cutoff.date()
                            else:
                                cutoff_value = normalize_value(
                                    cutoff.isoformat(), data_type
                                )
                        except (TypeError, ValueError):
                            log.warning(
                                "catalog: invalid retention policy on %s.%s",
                                schema.name,
                                table.name,
                            )
                            continue
                        expired = []
                        for partition in list(table.partitions):
                            if (
                                partition.state != "active"
                                or partition.upper is None
                                or cutoff_value is None
                            ):
                                continue
                            if self._partition_leased(
                                database.name,
                                schema.name,
                                table.name,
                                partition.name,
                            ):
                                continue
                            upper = normalize_value(
                                partition.upper, data_type
                            )
                            if upper is None:
                                continue
                            try:
                                if upper <= cutoff_value:
                                    expired.append(partition)
                            except TypeError:
                                continue
                        if not expired:
                            continue
                        for partition in expired:
                            folder = self._partition_folder(
                                database, schema, table, partition
                            )
                            if folder.is_dir():
                                try:
                                    shutil.rmtree(folder)
                                except OSError as exc:
                                    log.warning(
                                        "catalog: cannot remove expired "
                                        "partition folder %s: %s",
                                        folder,
                                        exc,
                                    )
                            table.partitions.remove(partition)
                            self._remove_entity(partition)
                            removed.append(
                                {
                                    "database": database.name,
                                    "schema": schema.name,
                                    "table": table.name,
                                    "partition": partition.name,
                                }
                            )
                        self._touch(table)
                        self._persist()
        return {"removed": removed}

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

        if _lookup(schema.tables, table_name) is not None:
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
        """Import a DuckDB database file into a new parquet-backed catalog DB.

        Tables from every non-system schema are exported to parquet and
        registered in the catalog. DuckDB views are counted but not imported;
        constraints, indexes and sequences are not represented in MDTPDB.
        """
        self._require_superuser(user, "IMPORT DUCKDB")

        source = Path(source_path or "").expanduser()
        if not source.is_file():
            raise CatalogError(f"DuckDB file not found: {source_path}")

        if name is None or not str(name).strip():
            name = re.sub(r"[^A-Za-z0-9_]+", "_", source.stem).strip("_")
        name = str(name).strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
            raise CatalogError(
                "database name must start with a letter/underscore and "
                "contain only letters, digits and underscores"
            )

        md = Metadata.get()
        if name in md.databases:
            raise CatalogError(f"database '{name}' already exists")

        # The source is read-only and separate from the catalog connection.
        try:
            src = duckdb.connect(str(source), read_only=True)
        except Exception as exc:
            raise CatalogError(
                f"cannot open DuckDB file '{source}': {exc}"
            ) from exc

        try:
            schema_rows = src.execute(
                "SELECT schema_name FROM information_schema.schemata "
                "WHERE schema_name NOT IN "
                "('information_schema', 'pg_catalog') "
                "ORDER BY schema_name"
            ).fetchall()
            table_rows = src.execute(
                "SELECT table_schema, table_name "
                "FROM information_schema.tables "
                "WHERE table_type = 'BASE TABLE' "
                "AND table_schema NOT IN "
                "('information_schema', 'pg_catalog') "
                "ORDER BY table_schema, table_name"
            ).fetchall()
            skipped_views = src.execute(
                "SELECT count(*) FROM information_schema.views "
                "WHERE table_schema NOT IN "
                "('information_schema', 'pg_catalog') "
                "AND table_name NOT LIKE 'sqlite_%' "
                "AND table_name NOT LIKE 'duckdb_%' "
                "AND table_name NOT LIKE 'pragma_%'"
            ).fetchone()[0]
        except Exception as exc:
            src.close()
            raise CatalogError(
                f"cannot inspect DuckDB file '{source}': {exc}"
            ) from exc

        def target_schema(source_schema: str) -> str:
            return self.default_schema if source_schema == "main" else source_schema

        def safe_component(value: str) -> str:
            if (
                not value
                or value in (".", "..")
                or "/" in value
                or "\\" in value
            ):
                raise CatalogError(
                    f"unsafe schema/table name in DuckDB file: {value!r}"
                )
            return value

        source_schemas = [safe_component(row[0]) for row in schema_rows]
        # Always have the default schema, even if the source only has main.
        target_schemas: list[str] = []
        for source_schema in source_schemas:
            target = target_schema(source_schema)
            if target not in target_schemas:
                target_schemas.append(target)
        if self.default_schema not in target_schemas:
            target_schemas.append(self.default_schema)
        if "public" in target_schemas and "main" in source_schemas and "public" in source_schemas:
            src.close()
            raise CatalogError(
                "source has both 'main' and 'public' schemas; cannot map both "
                "to the MDTPDB default schema"
            )

        # Resolve the data root from the default database: data/<name>.
        try:
            default_db = self._database(self.default_database)
        except CatalogError:
            default_db = next(iter(md.databases.values()))
        data_root = Path(default_db.location).parent
        location = data_root / name
        if location.exists():
            src.close()
            raise CatalogError(
                f"target folder already exists: {location}"
            )

        exported: list[tuple[str, str, Path, str, int]] = []
        try:
            location.mkdir(parents=True, exist_ok=False)
            for source_schema, table_name in table_rows:
                safe_component(source_schema)
                safe_component(table_name)
                target = target_schema(source_schema)
                table_dir = location / target / table_name
                table_dir.mkdir(parents=True, exist_ok=True)
                file_name = f"part-{uuid4().hex[:12]}.parquet"
                target_file = table_dir / file_name
                q_schema = '"' + source_schema.replace('"', '""') + '"'
                q_table = '"' + table_name.replace('"', '""') + '"'
                q_path = str(target_file).replace("'", "''")
                try:
                    rows = src.execute(
                        f"SELECT count(*) FROM {q_schema}.{q_table}"
                    ).fetchone()[0]
                    src.execute(
                        f"COPY (SELECT * FROM {q_schema}.{q_table}) "
                        f"TO '{q_path}' (FORMAT PARQUET)"
                    )
                except Exception as exc:
                    raise CatalogError(
                        f"cannot export {source_schema}.{table_name}: {exc}"
                    ) from exc
                exported.append((target, table_name, table_dir, file_name, rows))
        except Exception:
            shutil.rmtree(location, ignore_errors=True)
            src.close()
            raise
        finally:
            try:
                src.close()
            except Exception:
                pass

        created_db = False
        try:
            self._create_database(
                CreateDatabase(name=name, location=str(location)),
                user=user,
            )
            created_db = True
            for schema_name in target_schemas:
                if schema_name == self.default_schema:
                    continue
                self._create_schema(
                    CreateSchema(name=schema_name),
                    database_hint=name,
                    user=user,
                )
            total_rows = 0
            for target, table_name, table_dir, file_name, rows in exported:
                self._register_table(
                    RegisterTable(
                        parts=[target, table_name],
                        location=str(table_dir),
                    ),
                    database_hint=name,
                    files=[file_name],
                    user=user,
                )
                total_rows += int(rows or 0)
        except Exception:
            if created_db:
                self._rollback_import(name, location)
            else:
                shutil.rmtree(location, ignore_errors=True)
            raise

        log.info(
            "catalog: imported DuckDB database '%s' from %s "
            "(%d schema(s), %d table(s), %d row(s), %d view(s) skipped)",
            name,
            source,
            len(target_schemas),
            len(exported),
            total_rows,
            int(skipped_views or 0),
        )
        return {
            "database": name,
            "schemas": len(target_schemas),
            "tables": len(exported),
            "rows": total_rows,
            "views_skipped": int(skipped_views or 0),
            "location": str(location),
        }

    def _rollback_import(self, name: str, location: Path) -> None:
        """Best-effort removal of a partially imported database."""
        db = Metadata.get().get_database(name)
        try:
            if db is not None:
                for schema in list(db.schemas.values()):
                    for table in list(schema.tables.values()):
                        for column in list(table.columns):
                            self._remove_entity(column)
                        schema.tables.pop(table.name, None)
                        self._remove_entity(table)
                    db.schemas.pop(schema.name, None)
                    self._remove_entity(schema)
                Metadata.get().databases.pop(db.name, None)
                self._remove_entity(db)
                self._refresh_identity()
                self._persist()
        finally:
            shutil.rmtree(location, ignore_errors=True)

    def _requester_oids(self, user: str | None) -> set[int]:
        if not user:
            return set()
        requester = self._user(user)
        if requester is None:
            return set()
        oids = {requester.oid}
        catalog = MetadataObject.catalog
        role_ids = {
            membership.role_id
            for membership in catalog.get_all(RoleUserMetadata)
            if membership.user_id == requester.id
        }
        oids.update(
            role.oid
            for role in catalog.get_all(RoleMetadata)
            if role.id in role_ids
        )
        return oids

    def _require_owner_or_superuser(self, user: str | None, obj) -> None:
        if not user:
            return
        requester = self._user(user)
        if requester is not None and requester.is_superuser:
            return
        if obj is not None and getattr(obj, "owner_oid", 0) in self._requester_oids(user):
            return
        raise CatalogError(
            "permission denied: only the object owner or a superuser "
            "may change ownership"
        )

    def _principal(self, name: str | None, requester: str | None):
        if not name:
            raise CatalogError("owner name is required")
        if name.lower() in ("current_user", "session_user", "current_role"):
            name = requester
        if not name:
            raise CatalogError("current_user is not available")
        principal = self._user(name) or self._role(name)
        if principal is None:
            raise CatalogError(f"user or role '{name}' does not exist")
        return principal

    def _alter_owner(
        self,
        command: AlterOwner,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        kind = command.kind.lower()
        parts = command.parts

        if kind == "database":
            if len(parts) != 1:
                raise CatalogError("ALTER DATABASE OWNER: expected database name")
            target = _lookup(Metadata.get().databases, parts[0])
            if target is None:
                raise CatalogError(f"database '{parts[0]}' not found")
        elif kind == "schema":
            if len(parts) == 2:
                database = _lookup(Metadata.get().databases, parts[0])
                if database is None:
                    raise CatalogError(f"database '{parts[0]}' not found")
                schema_name = parts[1]
            elif len(parts) == 1:
                database = self._database(database_hint)
                schema_name = parts[0]
            else:
                raise CatalogError(
                    "ALTER SCHEMA OWNER: expected [db.]schema"
                )
            target = _lookup(database.schemas, schema_name)
            if target is None:
                raise CatalogError(
                    f"schema '{schema_name}' not found in database "
                    f"'{database.name}'"
                )
        elif kind in ("table", "view"):
            database, schema, name = self._table_scope(parts, database_hint)
            if kind == "table":
                target = _lookup(schema.tables, name)
            else:
                target = _lookup(schema.views, name)
            if target is None:
                raise CatalogError(f"{kind} '{schema.name}.{name}' does not exist")
        else:
            raise CatalogError(f"ALTER {kind.upper()} OWNER is not supported")

        self._require_owner_or_superuser(user, target)
        principal = self._principal(command.owner, user)
        if target.owner_oid != principal.oid:
            target.owner_oid = principal.oid
            self._persist()
        return None

    def _reassign_owned(
        self,
        command: ReassignOwned,
        user: str | None = None,
    ) -> None:
        self._require_superuser(user, "REASSIGN OWNED")
        old_owner = self._principal(command.old_owner, user)
        new_owner = self._principal(command.new_owner, user)
        if old_owner.oid == new_owner.oid:
            return None

        changed = 0
        metadata = Metadata.get()
        for database in metadata.databases.values():
            if database.owner_oid == old_owner.oid:
                database.owner_oid = new_owner.oid
                changed += 1
            for schema in database.schemas.values():
                if schema.owner_oid == old_owner.oid:
                    schema.owner_oid = new_owner.oid
                    changed += 1
                for table in schema.tables.values():
                    if table.owner_oid == old_owner.oid:
                        table.owner_oid = new_owner.oid
                        changed += 1
                for view in schema.views.values():
                    if view.owner_oid == old_owner.oid:
                        view.owner_oid = new_owner.oid
                        changed += 1

        if changed:
            self._persist()
        return None

    def _grant(
        self,
        command: Grant,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        self._require_superuser(
            user,
            "GRANT/REVOKE" if not command.revoke else "REVOKE",
        )
        db, schema, target, object_kind = self._grant_target(command, database_hint)

        catalog = MetadataObject.catalog
        subject = self._grantee(command.user)
        if subject is None:
            raise CatalogError(
                f"user or role '{command.user}' does not exist"
            )

        existing = {
            (grant.object_oid, grant.privilege.upper())
            for grant in catalog.get_all(GrantMetadata)
            if grant.subject_oid == subject.oid
        }

        # CONNECT on the database grants the right to request more resources.
        allowed = ("SELECT", "INSERT", "UPDATE", "CREATE", "DELETE", "CONNECT", "ALL")

        if command.revoke:
            names = {name.upper() for name in command.privileges}
            remove_all = "ALL" in names
            removed = 0
            for grant in list(catalog.get_all(GrantMetadata)):
                if grant.subject_oid != subject.oid:
                    continue
                if grant.object_oid != target.oid:
                    continue
                if not remove_all and grant.privilege.upper() not in names:
                    continue
                self._remove_entity(grant)
                removed += 1
            if removed:
                self._refresh_identity()
                self._persist()
            return None

        for privilege in command.privileges:
            name = privilege.upper()
            if name not in allowed:
                raise CatalogError(
                    f"privilege '{name}' is not supported "
                    f"(allowed: {', '.join(allowed)})"
                )
            if (target.oid, name) in existing:
                continue
            GrantMetadata(
                subject_oid=subject.oid,
                object_kind=object_kind,
                object_oid=target.oid,
                privilege=name,
            )

        self._refresh_identity()
        self._persist()
        return None

    def _role(self, name: str | None):
        if not name:
            return None
        return next(
            (
                role
                for role in MetadataObject.catalog.get_all(RoleMetadata)
                if role.name.lower() == name.lower()
            ),
            None,
        )

    def _grantee(self, name: str | None):
        user = self._user(name)
        if user is not None:
            return user
        return self._role(name)

    @staticmethod
    def _role_name(name: str) -> str:
        name = (name or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", name):
            raise CatalogError(
                "role name must start with a letter or underscore and "
                "contain only letters, digits, '_', '.' or '-'"
            )
        return name

    @_synchronized
    def create_role(self, name: str, user: str | None = None) -> dict:
        self._require_superuser(user, "CREATE ROLE")
        name = self._role_name(name)
        if self._user(name) is not None or self._role(name) is not None:
            raise CatalogError(f"role or user '{name}' already exists")
        RoleMetadata(name=name)
        self._refresh_identity()
        self._persist()
        return {"role": name, "created": True}

    @_synchronized
    def drop_role(
        self,
        name: str,
        if_exists: bool = False,
        user: str | None = None,
    ) -> dict:
        self._require_superuser(user, "DROP ROLE")
        role = self._role(name)
        if role is None:
            if if_exists:
                return {"role": name, "dropped": False}
            raise CatalogError(f"role '{name}' does not exist")

        catalog = MetadataObject.catalog

        # PostgreSQL refuses to drop a role that still owns objects. Leaving
        # owner_oid pointing at a removed role would silently lock the object
        # away from every non-superuser.
        owned = []
        for database in Metadata.get().databases.values():
            if database.owner_oid == role.oid:
                owned.append(f"database {database.name}")
            for schema in database.schemas.values():
                if schema.owner_oid == role.oid:
                    owned.append(f"schema {database.name}.{schema.name}")
                for table in schema.tables.values():
                    if table.owner_oid == role.oid:
                        owned.append(f"table {schema.name}.{table.name}")
                for view in schema.views.values():
                    if view.owner_oid == role.oid:
                        owned.append(f"view {schema.name}.{view.name}")
        if owned:
            raise CatalogError(
                f"role '{role.name}' owns objects; REASSIGN OWNED first: "
                + ", ".join(owned[:5])
            )

        for membership in list(catalog.get_all(RoleUserMetadata)):
            if membership.role_id == role.id:
                self._remove_entity(membership)
        for grant in list(catalog.get_all(GrantMetadata)):
            if grant.subject_oid == role.oid:
                self._remove_entity(grant)
        self._remove_entity(role)
        self._refresh_identity()
        self._persist()
        return {"role": name, "dropped": True}

    @_synchronized
    def grant_role(
        self,
        role_name: str,
        user_name: str,
        user: str | None = None,
    ) -> dict:
        self._require_superuser(user, "GRANT ROLE")
        role = self._role(role_name)
        member = self._user(user_name)
        if role is None:
            raise CatalogError(f"role '{role_name}' does not exist")
        if member is None:
            raise CatalogError(f"user '{user_name}' does not exist")
        for membership in MetadataObject.catalog.get_all(RoleUserMetadata):
            if membership.role_id == role.id and membership.user_id == member.id:
                return {"role": role.name, "user": member.name, "granted": True}
        RoleUserMetadata(user_id=member.id, role_id=role.id)
        self._refresh_identity()
        self._persist()
        return {"role": role.name, "user": member.name, "granted": True}

    @_synchronized
    def revoke_role(
        self,
        role_name: str,
        user_name: str,
        user: str | None = None,
    ) -> dict:
        self._require_superuser(user, "REVOKE ROLE")
        role = self._role(role_name)
        member = self._user(user_name)
        if role is None:
            raise CatalogError(f"role '{role_name}' does not exist")
        if member is None:
            raise CatalogError(f"user '{user_name}' does not exist")
        removed = 0
        for membership in list(
            MetadataObject.catalog.get_all(RoleUserMetadata)
        ):
            if membership.role_id == role.id and membership.user_id == member.id:
                self._remove_entity(membership)
                removed += 1
        if removed:
            self._refresh_identity()
            self._persist()
        return {
            "role": role.name,
            "user": member.name,
            "revoked": bool(removed),
        }

    def _user(self, name: str | None):
        if not name:
            return None

        return next(
            (
                user
                for user in MetadataObject.catalog.get_all(UserMetadata)
                if user.name.lower() == name.lower()
            ),
            None,
        )

    @_synchronized
    def _alter_default_privileges(
        self,
        command: AlterDefaultPrivileges,
        database_hint: str | None,
        user: str | None,
    ) -> None:
        database = self._database(database_hint)

        owner_name = command.owner or user
        if not owner_name:
            raise CatalogError(
                "ALTER DEFAULT PRIVILEGES requires an authenticated user "
                "or FOR ROLE"
            )

        owner = self._user(owner_name)
        if owner is None:
            raise CatalogError(f"user '{owner_name}' does not exist")

        requester = self._user(user)
        if command.owner is not None:
            if requester is None or (
                owner.oid != requester.oid and not requester.is_superuser
            ):
                raise CatalogError(
                    "permission denied to alter default privileges for "
                    f"role '{owner_name}'"
                )

        if not command.privileges:
            raise CatalogError("ALTER DEFAULT PRIVILEGES: privileges are required")
        if not command.grantees:
            raise CatalogError("ALTER DEFAULT PRIVILEGES: grantee is required")

        grantees = []
        for name in command.grantees:
            grantee = self._grantee(name)
            if grantee is None:
                raise CatalogError(
                    f"user or role '{name}' does not exist"
                )
            grantees.append(grantee)

        if command.schemas:
            schema_ids = []
            for name in command.schemas:
                schema = _lookup(database.schemas, name)
                if schema is None:
                    raise CatalogError(
                        f"schema '{name}' not found in database "
                        f"'{database.name}'"
                    )
                schema_ids.append(schema.oid)
        else:
            schema_ids = [0]

        allowed = {
            "table": ["SELECT", "INSERT", "UPDATE", "DELETE"],
            "schema": ["USAGE", "CREATE"],
        }[command.object_kind]

        privileges = []
        for privilege in command.privileges:
            name = privilege.upper().strip()
            if name in ("ALL", "ALL PRIVILEGES"):
                privileges.extend(allowed)
                continue
            if name not in allowed:
                raise CatalogError(
                    f"privilege '{name}' is not supported for "
                    f"{command.object_kind}s "
                    f"(allowed: {', '.join(allowed)})"
                )
            privileges.append(name)

        # De-duplicate while preserving order.
        privileges = list(dict.fromkeys(privileges))
        grantee_oids = {grantee.oid for grantee in grantees}

        catalog = MetadataObject.catalog
        defaults = [
            default
            for default in catalog.get_all(DefaultPrivilegeMetadata)
            if default.owner_oid == owner.oid
            and default.database_oid == database.oid
            and default.object_kind == command.object_kind
        ]

        if command.revoke:
            removed = 0
            for default in defaults:
                if (
                    default.schema_oid in schema_ids
                    and default.subject_oid in grantee_oids
                    and default.privilege.upper() in privileges
                ):
                    self._remove_entity(default)
                    removed += 1

            if removed:
                self._refresh_identity()
                self._persist()
            return None

        existing = {
            (
                default.owner_oid,
                default.database_oid,
                default.schema_oid,
                default.object_kind,
                default.subject_oid,
                default.privilege.upper(),
            )
            for default in defaults
        }

        for schema_id in schema_ids:
            for grantee in grantees:
                for privilege in privileges:
                    key = (
                        owner.oid,
                        database.oid,
                        schema_id,
                        command.object_kind,
                        grantee.oid,
                        privilege,
                    )
                    if key in existing:
                        continue

                    DefaultPrivilegeMetadata(
                        owner_oid=owner.oid,
                        database_oid=database.oid,
                        schema_oid=schema_id,
                        object_kind=command.object_kind,
                        subject_oid=grantee.oid,
                        privilege=privilege,
                        grantable=command.grantable,
                    )

        self._refresh_identity()
        self._persist()
        return None

    def _apply_default_privileges(
        self,
        database,
        schema,
        obj,
        object_kind: str,
        user: str | None,
    ) -> None:
        """Grant default privileges to a newly created object."""
        owner = self._user(user)
        if owner is None:
            return

        catalog = MetadataObject.catalog
        defaults = [
            default
            for default in catalog.get_all(DefaultPrivilegeMetadata)
            if default.owner_oid == owner.oid
            and default.database_oid == database.oid
            and default.object_kind == object_kind
            and default.schema_oid in (0, schema.oid)
        ]
        if not defaults:
            return

        existing = {
            (grant.subject_oid, grant.object_oid, grant.privilege.upper())
            for grant in catalog.get_all(GrantMetadata)
        }

        for default in defaults:
            key = (default.subject_oid, obj.oid, default.privilege.upper())
            if key in existing:
                continue

            GrantMetadata(
                subject_oid=default.subject_oid,
                object_kind=object_kind,
                object_oid=obj.oid,
                privilege=default.privilege,
                grantable=default.grantable,
            )
            existing.add(key)

    def _grant_target(self, command: Grant, database_hint: str | None):
        """Grant target: (database, schema|None, object, object kind)."""
        if command.object_kind == "database":
            name = command.parts[0] if command.parts else None
            if not name:
                raise CatalogError("GRANT ON DATABASE: name is required")

            database = _lookup(Metadata.get().databases, name)
            if database is None:
                raise CatalogError(f"database '{name}' not found")

            return database, None, database, "database"

        if command.object_kind == "schema":
            if len(command.parts) >= 2:
                database_name, schema_name = command.parts[0], command.parts[1]
                database = _lookup(Metadata.get().databases, database_name)
                if database is None:
                    raise CatalogError(f"database '{database_name}' not found")
            else:
                if not command.parts:
                    raise CatalogError("GRANT ON SCHEMA: name is required")
                database = self._database(database_hint)
                schema_name = command.parts[0]

            schema = _lookup(database.schemas, schema_name)
            if schema is None:
                raise CatalogError(
                    f"schema '{schema_name}' not found in database "
                    f"'{database.name}'"
                )

            return database, schema, schema, "schema"

        database, schema, table_name = self._table_scope(
            command.parts, database_hint
        )
        table = _lookup(schema.tables, table_name)
        if table is not None:
            return database, schema, table, "table"

        if command.object_kind == "view" or table is None:
            view = _lookup(schema.views, table_name)
            if view is not None:
                return database, schema, view, "view"

        raise CatalogError(
            f"table or view '{schema.name}.{table_name}' is not registered"
        )

    def _require_superuser(self, user: str | None, action: str) -> None:
        # No user means the open/bootstrap mode (tests and a catalog without
        # users). Production SQL always passes an authenticated user.
        if not user:
            return
        requester = self._user(user)
        if requester is not None and requester.is_superuser:
            return
        raise CatalogError(f"permission denied: {action} requires a superuser")

    def _authorize(
        self,
        user: str | None,
        privileges,
        database,
        schema,
        obj=None,
    ) -> None:
        if not user:
            return

        checker = PermissionChecker(Metadata.get(), user)
        try:
            checker.check(privileges, database, schema, obj)
        except RewriteError as exc:
            raise CatalogError(str(exc)) from exc

    def _create_view(
        self,
        command: CreateView,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, name = self._table_scope(command.parts, database_hint)

        if _lookup(schema.tables, name) or _lookup(schema.views, name):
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

    def _require_object_owner(
        self,
        user: str | None,
        obj,
        action: str,
    ) -> None:
        if not user:
            return
        requester = self._user(user)
        if requester is not None and requester.is_superuser:
            return
        if obj is not None and getattr(obj, "owner_oid", 0) in self._requester_oids(user):
            return
        raise CatalogError(
            f"permission denied: only the object owner or a superuser may {action}"
        )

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
                    _lookup(schema.tables, name) is None
                    and _lookup(schema.views, name) is None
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
        target_schema = _lookup(database.schemas, command.new_schema)
        if target_schema is None:
            raise CatalogError(
                f"schema '{command.new_schema}' not found in database "
                f"'{database.name}'"
            )

        if target_schema.name.lower() == source_schema.name.lower():
            return None

        if command.kind == "view":
            obj = _lookup(source_schema.views, name)
            if obj is None:
                raise CatalogError(
                    f"view '{source_schema.name}.{name}' does not exist"
                )
            if _lookup(target_schema.views, name) is not None:
                raise CatalogError(
                    f"view '{target_schema.name}.{name}' already exists"
                )
            if _lookup(target_schema.tables, name) is not None:
                raise CatalogError(
                    f"table '{target_schema.name}.{name}' already exists"
                )
        else:
            obj = _lookup(source_schema.tables, name)
            if obj is None:
                raise CatalogError(
                    f"table '{source_schema.name}.{name}' does not exist"
                )
            if (
                _lookup(target_schema.tables, name) is not None
                or _lookup(target_schema.views, name) is not None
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
        table = _lookup(schema.tables, name)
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
        temporary = staging / (new_name + ".tmp")

        definitions = ", ".join(
            f"{_sql_identifier(column.name)} {column.data_type}"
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
            pq.write_table(data, temporary)
            os.replace(temporary, staged_path)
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
        table = _lookup(schema.tables, name)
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
            view = _lookup(schema.views, name)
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

        table = _lookup(schema.tables, name)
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
            return _lookup(schema.tables, table_name) is not None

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

    @_synchronized
    def begin_promotion(
        self,
        parts: list[str],
        database_hint: str | None = None,
        user: str | None = None,
        replace: bool = False,
        if_not_exists: bool = False,
    ) -> dict:
        """
        Prepare a target file for `CREATE TABLE ... AS SELECT`.

        The session process writes parquet directly to `temp_path` and renames
        it to `file_path`; the parent only updates the manifest afterwards, so
        the result is never materialized in the parent process.
        """
        with self._lock:
            database, schema, table_name = self._table_scope(parts, database_hint)
            existing = _lookup(schema.tables, table_name)

            if existing is not None:
                if if_not_exists:
                    return {
                        "skip": True,
                        "database": database.name,
                        "schema": schema.name,
                        "table": table_name,
                        "location": existing.location or "",
                        "rows": 0,
                        "columns": len(existing.columns),
                        "created": False,
                        "mode": "none",
                    }

                if not replace:
                    raise CatalogError(
                        f'relation "{schema.name}.{table_name}" already exists'
                    )

            self._authorize(user, ("CREATE",), database, schema)

            if existing is not None and existing.location:
                if is_s3_uri(existing.location):
                    raise CatalogError(
                        "external S3 tables are read-only; use a local target"
                    )
                folder = Path(existing.location)
            else:
                folder = Path(database.location) / schema.name / table_name

            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(
                    f"cannot create table folder '{folder}': {exc}"
                ) from exc

            token = uuid4().hex[:12]
            file_name = f"part-{token}.parquet"
            temp_name = f".part-{token}.parquet.tmp"

            return {
                "skip": False,
                "parts": list(parts),
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "folder": str(folder),
                "file": file_name,
                "file_path": str((folder / file_name).resolve()),
                "temp_path": str((folder / temp_name).resolve()),
                "replace": replace,
                "existing": existing is not None,
                "user": user,
                "rows": 0,
            }

    @_synchronized
    def promote(
        self,
        parts: list[str],
        data: pa.Table,
        database_hint: str | None = None,
        user: str | None = None,
        replace: bool = False,
        if_not_exists: bool = False,
    ) -> dict:
        """
        Programmatic promotion of an in-memory Arrow table.

        SQL `CREATE TABLE ... AS SELECT` uses `begin_promotion` /
        `finish_promotion` instead: the session process writes parquet itself.
        """
        if data.num_columns == 0:
            raise CatalogError("cannot create a table without columns")

        state = self.begin_promotion(
            parts,
            database_hint,
            user=user,
            replace=replace,
            if_not_exists=if_not_exists,
        )
        if state.get("skip"):
            return state

        temp_path = Path(state["temp_path"])
        file_path = Path(state["file_path"])

        try:
            pq.write_table(data, temp_path)
            os.replace(temp_path, file_path)
            state["rows"] = data.num_rows
            return self.finish_promotion(state)
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    @_synchronized
    def finish_promotion(self, state: dict) -> dict:
        """Register the parquet file written by the session process."""
        with self._lock:
            _, schema, table_name = self._table_scope(
                state["parts"],
                state["database"],
            )
            existing = _lookup(schema.tables, table_name)

            if existing is None:
                self._register_table(
                    RegisterTable(
                        parts=state["parts"],
                        location=state["folder"],
                    ),
                    state["database"],
                    files=[state["file"]],
                    user=state.get("user"),
                    columns=state.get("columns"),
                )
                created = True
            elif state["replace"]:
                existing.files = [state["file"]]
                if state.get("columns") is not None:
                    existing.columns = []
                    for index, column in enumerate(state["columns"]):
                        existing.add_column(
                            ColumnMetadata(
                                table_id=existing.id,
                                name=column["name"],
                                data_type=column["data_type"],
                                nullable=column["nullable"],
                                ordinal=index,
                            )
                        )
                self._persist()
                created = False
            else:
                raise CatalogError(
                    f'relation "{schema.name}.{table_name}" already exists'
                )

            return {
                "database": state["database"],
                "schema": state["schema"],
                "table": state["table"],
                "location": state["folder"],
                "file": state["file"],
                "rows": state.get("rows", 0),
                "created": created,
                "mode": "overwrite" if state["replace"] else "create",
            }

    def _ingest_partitioned(
        self,
        table: TableMetadata,
        database,
        schema,
        folder: Path,
        data: pa.Table,
        mode: str,
        operation_id: str | None,
    ) -> dict:
        """Append Arrow rows to catalog-managed partitions."""
        if mode != "append":
            raise CatalogError(
                "overwrite ingest is not supported for partitioned tables; "
                "use append mode or truncate the target partition first"
            )
        if not data.num_columns:
            raise CatalogError("cannot load a table without columns")
        key = table.partition_column
        if not key or key not in data.column_names:
            raise CatalogError(
                f"partition key column '{key}' is missing from ingest data"
            )
        data_type = self._partition_column_type(table, table.partition_strategy)
        key_index = data.schema.get_field_index(key)
        values = data.column(key_index).to_pylist()

        token = operation_id or uuid4().hex[:12]
        groups: dict[str, list[int]] = {}
        for index, value in enumerate(values):
            if value is None:
                raise CatalogError(
                    f"partition key '{key}' cannot be NULL"
                )
            try:
                canonical = canonical_value(value, data_type)
            except (TypeError, ValueError) as exc:
                raise CatalogError(
                    f"invalid partition value for type {data_type}: {exc}"
                ) from exc
            partition = find_partition(
                table.partitions,
                table.partition_strategy,
                data_type,
                value,
            )
            if partition is None:
                partition = self._auto_create_partition(
                    table,
                    database,
                    schema,
                    data_type,
                    value,
                )
            if partition is None:
                raise CatalogError(
                    f"no partition for {key}={canonical}"
                )
            groups.setdefault(partition.name, []).append(index)

        if not groups:
            return {
                "database": database.name,
                "schema": schema.name,
                "table": table.name,
                "location": str(folder),
                "file": None,
                "rows": 0,
                "columns": data.num_columns,
                "registered": False,
                "mode": mode,
            }

        written: list[str] = []
        for partition_name, indices in groups.items():
            partition = next(
                item for item in table.partitions if item.name == partition_name
            )
            file_name = (
                f"dml-{token}-{partition.name}.parquet"
                if operation_id
                else f"part-{token}-{partition.name}.parquet"
            )
            if operation_id and file_name in partition.files:
                # Replay of an operation that has already reached the manifest.
                continue
            partition_folder = (
                folder / (partition.directory or f"partitions/{partition.name}")
            )
            partition_folder.mkdir(parents=True, exist_ok=True)
            destination = partition_folder / file_name
            temporary = destination.with_suffix(destination.suffix + ".tmp")
            subset = data.take(pa.array(indices, type=pa.int64()))
            try:
                pq.write_table(subset, temporary)
                os.replace(temporary, destination)
            except Exception as exc:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
                raise CatalogError(
                    f"cannot write partition parquet '{destination}': {exc}"
                ) from exc
            if file_name not in partition.files:
                partition.files.append(file_name)
            partition.rows += subset.num_rows
            partition.file_bytes += destination.stat().st_size
            written.append(file_name)
            self._touch(partition)

        self._touch(table)
        self._persist()
        if table.partition_retention:
            self.prune_expired_partitions()
        return {
            "database": database.name,
            "schema": schema.name,
            "table": table.name,
            "location": str(folder),
            "file": written[0] if len(written) == 1 else None,
            "files": written,
            "rows": data.num_rows,
            "columns": data.num_columns,
            "registered": False,
            "mode": mode,
        }

    @_synchronized
    def ingest(
        self,
        parts: list[str],
        data: pa.Table,
        database_hint: str | None = None,
        user: str | None = None,
        mode: str = "append",
        operation_id: str | None = None,
    ) -> dict:
        """
        Write an Arrow table into the table's parquet folder.

        `mode="append"` adds the file to the manifest; `mode="overwrite"`
        makes it the only entry (atomically; old files are removed later by
        compaction).

        If the table is not registered yet, it is registered (columns are read
        from the folder after writing). Privileges: CREATE on the schema for a
        new table, INSERT for an existing one.
        """
        if mode not in ("append", "overwrite"):
            raise CatalogError("mode must be 'append' or 'overwrite'")

        # Permission check and folder selection are under the lock; the file
        # write is outside it, otherwise parallel loads serialize on parquet IO.
        with self._lock:
            database, schema, table_name = self._table_scope(parts, database_hint)

            existing = _lookup(schema.tables, table_name)
            if existing is None:
                self._authorize(user, ("CREATE",), database, schema)
            else:
                self._authorize(user, ("INSERT",), database, schema, existing)
            if existing is not None and existing.location:
                if is_s3_uri(existing.location):
                    raise CatalogError(
                        "external S3 tables are read-only; ingest into a local table"
                    )
                folder = Path(existing.location)
            else:
                folder = Path(database.location) / schema.name / table_name

            if data.num_columns == 0:
                raise CatalogError("cannot load a table without columns")

            if existing is not None and existing.partition_strategy:
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CatalogError(
                        f"cannot create table folder '{folder}': {exc}"
                    ) from exc
                return self._ingest_partitioned(
                    existing,
                    database,
                    schema,
                    folder,
                    data,
                    mode,
                    operation_id,
                )

            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(
                    f"cannot create table folder '{folder}': {exc}"
                ) from exc

        token = operation_id or uuid4().hex[:12]
        file_path = (
            folder / f"dml-{token}.parquet"
            if operation_id
            else folder / f"part-{token}.parquet"
        )
        temp_path = file_path.with_suffix(file_path.suffix + ".tmp")

        # Write to a temporary file and rename: readers and registration
        # never see a partially written parquet file.
        try:
            pq.write_table(data, temp_path)
            os.replace(temp_path, file_path)
        except Exception as exc:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise CatalogError(
                f"cannot write parquet '{file_path}': {exc}"
            ) from exc

        # The manifest is updated under the lock against fresh catalog state:
        # parallel ingests into one table do not lose files.
        with self._lock:
            database, schema, table_name = self._table_scope(parts, database_hint)
            existing = _lookup(schema.tables, table_name)

            registered_now = existing is None
            if registered_now:
                self._register_table(
                    RegisterTable(parts=parts, location=str(folder)),
                    database_hint,
                    files=[file_path.name],
                    user=user,
                )
            elif mode == "overwrite":
                existing.files = [file_path.name]
                self._persist()
            else:
                if existing.files:
                    if file_path.name not in existing.files:
                        existing.files.append(file_path.name)
                        self._touch(existing)
                else:
                    # External table (a ready dataset folder): the first
                    # ingest switches it to managed mode with a manifest.
                    existing.files = sorted(
                        path.name for path in folder.glob("*.parquet")
                    )
                self._persist()

            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "location": str(folder),
                "file": file_path.name,
                "rows": data.num_rows,
                "columns": data.num_columns,
                "registered": registered_now,
                "mode": mode,
            }

    @_synchronized
    def replace_table_data(
        self,
        parts: list[str],
        data: pa.Table,
        expected_files: list[str],
        database_hint: str | None = None,
        user: str | None = None,
        privilege: str = "UPDATE",
        operation_id: str | None = None,
    ) -> dict:
        """Atomically replace a managed table with a new parquet file.

        The caller must have read the table snapshot identified by
        ``expected_files``.  If another writer or compaction changed the
        manifest meanwhile, the operation is rejected with a serialization
        failure instead of silently losing an update.
        """
        if data.num_columns == 0:
            raise CatalogError("cannot write a table without columns")

        with self._lock:
            database, schema, table_name = self._table_scope(parts, database_hint)
            table = _lookup(schema.tables, table_name)
            if table is None:
                raise CatalogError(f"table '{schema.name}.{table_name}' not found")
            if not table.files:
                raise CatalogError(
                    "permanent DML requires a managed table with a file manifest"
                )
            self._authorize(user, (privilege,), database, schema, table)
            file_name = (
                f"dml-{operation_id}.parquet"
                if operation_id
                else f"dml-{uuid4().hex}.parquet"
            )
            if operation_id and list(table.files) == [file_name]:
                return {
                    "database": database.name,
                    "schema": schema.name,
                    "table": table_name,
                    "file": file_name,
                    "rows": data.num_rows,
                    "already_applied": True,
                }
            if list(table.files) != list(expected_files):
                raise CatalogError(
                    "table changed while the DML job was running; retry"
                )

            folder = Path(table.location or (Path(database.location) / schema.name / table_name))
            if is_s3_uri(str(folder)):
                raise CatalogError("external S3 tables are read-only")
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(f"cannot create table folder '{folder}': {exc}") from exc

            temp_path = folder / (file_name + ".tmp")
            final_path = folder / file_name
            try:
                pq.write_table(data, temp_path)
                os.replace(temp_path, final_path)
            except Exception as exc:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                try:
                    final_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise CatalogError(f"cannot write parquet '{final_path}': {exc}") from exc

            table.files = [file_name]
            table.location = str(folder)
            self._persist()
            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "file": file_name,
                "rows": data.num_rows,
            }

    @_synchronized
    def replace_table_files(
        self,
        parts: list[str],
        expected_files: list[str],
        new_files: list[str],
        staged_files: dict[str, Path],
        database_hint: str | None = None,
        user: str | None = None,
        privilege: str = "UPDATE",
    ) -> dict:
        """Commit a per-file rewrite with one atomic manifest swap.

        ``staged_files`` maps the final file name to a fully written temporary
        file in the table's staging directory.  All renames happen under the
        catalog lock; readers only observe the old or the new manifest.
        """
        if not new_files:
            raise CatalogError("a managed table must keep at least one file")

        with self._lock:
            database, schema, table_name = self._table_scope(parts, database_hint)
            table = _lookup(schema.tables, table_name)
            if table is None:
                raise CatalogError(f"table '{schema.name}.{table_name}' not found")
            if not table.files:
                raise CatalogError(
                    "permanent DML requires a managed table with a file manifest"
                )
            self._authorize(user, (privilege,), database, schema, table)
            if list(table.files) != list(expected_files):
                raise CatalogError(
                    "table changed while the DML job was running; retry"
                )

            folder = Path(table.location or (Path(database.location) / schema.name / table_name))
            if is_s3_uri(str(folder)):
                raise CatalogError("external S3 tables are read-only")
            folder.mkdir(parents=True, exist_ok=True)

            moved: list[Path] = []
            try:
                for name, staged in staged_files.items():
                    final = folder / name
                    os.replace(staged, final)
                    moved.append(final)
                table.files = list(new_files)
                table.location = str(folder)
                self._persist()
            except Exception as exc:
                # Manifest is not changed on failure. New files are orphans
                # and are cleaned by compaction/staging cleanup later.
                raise CatalogError(f"cannot commit staged DML files: {exc}") from exc

            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "files": list(new_files),
            }

    @_synchronized
    def replace_partition_files(
        self,
        parts: list[str],
        replacements: dict[str, dict],
        database_hint: str | None = None,
        user: str | None = None,
        privilege: str = "UPDATE",
    ) -> dict:
        """Atomically swap files/statistics for one or more partitions.

        ``replacements`` maps a partition name to a dict with
        ``expected_files``, ``new_files``, ``staged_files``, ``rows`` and
        ``file_bytes``.  Every replacement is validated before any manifest
        change.  Files are moved under the catalog lock; a failure before the
        final persist leaves the old manifest valid (new files are orphans).
        """
        if not replacements:
            return {"partitions": {}}

        with self._lock:
            database, schema, table_name = self._table_scope(parts, database_hint)
            table = _lookup(schema.tables, table_name)
            if table is None:
                raise CatalogError(f"table '{schema.name}.{table_name}' not found")
            if not table.partition_strategy:
                raise CatalogError(
                    "replace_partition_files requires a partitioned table"
                )
            self._authorize(user, (privilege,), database, schema, table)

            folder = Path(
                table.location or (Path(database.location) / schema.name / table_name)
            )
            if is_s3_uri(str(folder)):
                raise CatalogError("external S3 tables are read-only")

            prepared = []
            for partition_name, item in replacements.items():
                partition = next(
                    (
                        candidate
                        for candidate in table.partitions
                        if candidate.name == partition_name
                    ),
                    None,
                )
                if partition is None:
                    raise CatalogError(
                        f"partition '{partition_name}' does not exist"
                    )
                expected = list(item.get("expected_files", []))
                if list(partition.files) != expected:
                    raise CatalogError(
                        f"partition '{partition_name}' changed while the DML "
                        "job was running; retry"
                    )
                new_files = list(item.get("new_files", []))
                staged = dict(item.get("staged_files", {}))
                prepared.append(
                    (partition, expected, new_files, staged, item)
                )

            try:
                for partition, _expected, _new_files, staged, _item in prepared:
                    partition_folder = self._partition_folder(
                        database, schema, table, partition
                    )
                    partition_folder.mkdir(parents=True, exist_ok=True)
                    for name, staged_path in staged.items():
                        os.replace(staged_path, partition_folder / name)
                for partition, _expected, new_files, _staged, item in prepared:
                    partition.files = list(new_files)
                    partition.rows = int(item.get("rows", 0))
                    partition.file_bytes = int(item.get("file_bytes", 0))
                    self._touch(partition)
                self._touch(table)
                self._persist()
            except CatalogError:
                raise
            except Exception as exc:
                raise CatalogError(
                    f"cannot commit staged partition DML files: {exc}"
                ) from exc

            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "partitions": {
                    partition.name: {
                        "files": list(new_files),
                        "rows": partition.rows,
                    }
                    for partition, _expected, new_files, _staged, _item in prepared
                },
            }

    @_synchronized
    def apply_compaction(
        self,
        database: str,
        schema: str,
        table: str,
        merged_from: list[str],
        merged_to: list[str],
    ) -> bool:
        """
        Atomically replace the table file set with the compaction result.

        Returns False if the table changed while the merge was running (for
        example, new data arrived); in that case the manifest must not be
        updated.
        """
        with self._lock:
            metadata = Metadata.get()
            db = _lookup(metadata.databases, database)
            schema_obj = _lookup(db.schemas, schema) if db else None
            table_obj = _lookup(schema_obj.tables, table) if schema_obj else None

            if table_obj is None or not table_obj.files:
                return False

            current = list(table_obj.files)
            replaced = set(merged_from)

            if not replaced.issubset(current):
                return False

            table_obj.files = [
                name for name in current if name not in replaced
            ] + list(merged_to)

            self._persist()
            return True

    def apply_partition_compaction(
        self,
        database: str,
        schema: str,
        table: str,
        partition_name: str,
        merged_from: list[str],
        merged_to: list[str],
    ) -> bool:
        """Atomically replace files of one partition after compaction.

        The operation is a manifest CAS: it fails when any source file has
        already been replaced by DML, another compaction or a partition drop.
        New files from concurrent writers are preserved.
        """
        with self._lock:
            metadata = Metadata.get()
            db = _lookup(metadata.databases, database)
            schema_obj = _lookup(db.schemas, schema) if db else None
            table_obj = _lookup(schema_obj.tables, table) if schema_obj else None
            if table_obj is None or not table_obj.partition_strategy:
                return False
            partition = next(
                (
                    item
                    for item in table_obj.partitions
                    if item.name == partition_name
                ),
                None,
            )
            if partition is None:
                return False
            current = list(partition.files)
            replaced = set(merged_from)
            if not replaced.issubset(current):
                return False
            partition.files = [
                name for name in current if name not in replaced
            ] + list(merged_to)
            try:
                folder = self._partition_folder(
                    db, schema_obj, table_obj, partition
                )
                partition.file_bytes = sum(
                    (folder / name).stat().st_size
                    for name in partition.files
                )
            except OSError:
                pass
            self._touch(partition)
            self._touch(table_obj)
            self._persist()
            return True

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

        schema = _lookup(db.schemas, schema_name)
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
