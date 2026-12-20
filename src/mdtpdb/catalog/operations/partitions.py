# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog-managed partitioning, partition leases and retention."""

from __future__ import annotations

import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import duckdb
import pyarrow as pa
from sqlglot import exp

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import Metadata, PartitionMetadata, TableMetadata
from mdtpdb.catalog.operations.partition_sources import CatalogPartitionSource
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import duckdb_compression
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
from mdtpdb.sql.text import lookup_name, quote_identifier
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.storage.files.store import FileStore, fsync_directory, fsync_file
from mdtpdb.storage.files.s3 import is_s3_uri

if TYPE_CHECKING:
    from mdtpdb.catalog.operations.service import CatalogService


class CatalogPartitionService:
    """Partition metadata operations, leases and retention."""

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog
        self.sources = CatalogPartitionSource(catalog)
        self._partition_leases: dict[tuple, dict] = {}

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
        database, schema, table_name = self.catalog._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, table_name)
        if table is None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' does not exist"
            )
        self.catalog._require_object_owner(user, table, "partition table")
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
        self.catalog.assert_no_active_readers("PARTITION TABLE")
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

        key_sql = quote_identifier(column.name)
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
                    "(FORMAT PARQUET, PARTITION_BY (__mdp_partition), "
                    f"COMPRESSION {duckdb_compression(self.catalog.parquet_compression)})"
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
                                "(FORMAT PARQUET, "
                                f"COMPRESSION {duckdb_compression(self.catalog.parquet_compression)})"
                            ).fetchone()
                            fsync_file(temporary)
                            os.replace(temporary, final_path)
                            fsync_directory(partition_folder)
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
            self.catalog._touch(table)
            self.catalog._persist()

            # The flat source files are no longer referenced.  The original
            # source table (if this table was created as a copy) is untouched;
            # readers on an older snapshot may still need these files, so only
            # remove them after the new manifest is published.
            if self.catalog.can_delete_data():
                for path in source_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning(
                            "catalog: cannot remove old table file %s: %s",
                            path,
                            exc,
                        )
            else:
                log.info(
                    "catalog: active readers retain old flat table files for %s",
                    table_name,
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

    def _new_partition(
        self, table, command, data_type: str
    ) -> PartitionMetadata:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", command.name):
            raise CatalogError("partition name must be a simple SQL identifier")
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
                    raise CatalogError("RANGE partition requires lower < upper")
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
            else:
                raise CatalogError(
                    "partitioning supports RANGE and LIST"
                )
        except CatalogError:
            raise
        except (TypeError, ValueError) as exc:
            raise CatalogError(
                f"invalid partition value for type {data_type}: {exc}"
            ) from exc
        return partition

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
        with self.catalog._lock:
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
        with self.catalog._lock:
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
        database, schema, table_name = self.catalog._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, table_name)
        if table is None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' does not exist"
            )
        self.catalog._require_object_owner(user, table, f"{command.action} partition")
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
            data_type = self._partition_column_type(table, table.partition_strategy)
            partition = self._new_partition(table, command, data_type)
            folder = self._partition_folder(database, schema, table, partition)
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(
                    f"cannot create partition folder '{folder}': {exc}"
                ) from exc
            table.add_partition(partition)
            self.catalog._touch(table)
            self.catalog._persist()
            return None

        if command.action == "attach":
            if current is not None:
                raise CatalogError(
                    f"partition '{command.name}' already exists"
                )
            data_type = self._partition_column_type(table, table.partition_strategy)
            partition = self._new_partition(table, command, data_type)
            _source, _source_folder, source_paths = self.sources.resolve(
                database, table, command, user
            )
            rows = self.sources.validate_rows(table, source_paths, partition)
            folder = self._partition_folder(database, schema, table, partition)
            names, total = self.sources.copy_files(source_paths, folder)
            partition.files = names
            partition.rows = rows
            partition.file_bytes = total
            table.add_partition(partition)
            self.catalog._touch(table)
            try:
                self.catalog._persist()
            except Exception:
                table.partitions.remove(partition)
                for name in names:
                    try:
                        (folder / name).unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            return None

        if current is None:
            raise CatalogError(
                f"partition '{command.name}' does not exist in "
                f"'{schema.name}.{table_name}'"
            )
        if command.action in (
            "drop",
            "detach",
            "truncate",
            "replace",
            "exchange",
        ) and self._partition_leased(
            database.name, schema.name, table.name, current.name
        ):
            raise CatalogError(
                f"partition '{schema.name}.{table_name}/{current.name}' "
                "is leased by an in-flight operation"
            )
        folder = self._partition_folder(database, schema, table, current)

        if command.action == "replace":
            _source, _source_folder, source_paths = self.sources.resolve(
                database, table, command, user
            )
            rows = self.sources.validate_rows(table, source_paths, current)
            names, total = self.sources.copy_files(source_paths, folder)
            old_files = list(current.files)
            old_rows = current.rows
            old_bytes = current.file_bytes
            current.files = names
            current.rows = rows
            current.file_bytes = total
            self.catalog._touch(current)
            self.catalog._touch(table)
            try:
                self.catalog._persist()
            except Exception:
                current.files = old_files
                current.rows = old_rows
                current.file_bytes = old_bytes
                for name in names:
                    try:
                        (folder / name).unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            old_paths = [folder / name for name in old_files]
            if self.catalog.can_delete_data():
                for path in old_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning(
                            "catalog: cannot remove replaced partition file %s: %s",
                            path,
                            exc,
                        )
            else:
                log.info(
                    "catalog: active readers retain replaced partition files"
                )
            return None

        if command.action == "exchange":
            source, source_folder, source_paths = self.sources.resolve(
                database, table, command, user
            )
            rows = self.sources.validate_rows(table, source_paths, current)
            old_files = list(current.files)
            if not old_files:
                raise CatalogError(
                    "EXCHANGE PARTITION requires a non-empty target partition"
                )
            old_paths = [folder / name for name in old_files]
            missing = [str(path) for path in old_paths if not path.is_file()]
            if missing:
                raise CatalogError(
                    "target partition files are missing: "
                    + ", ".join(missing[:3])
                )
            # Both sides get hard links, so no parquet bytes are copied.  The
            # original files stay in place until the catalog commit; active
            # readers can therefore keep reading their old snapshot.
            target_links, target_bytes = self.sources.link_files(
                source_paths, folder, prefix="exchange-target"
            )
            try:
                source_links, _source_bytes = self.sources.link_files(
                    old_paths, source_folder, prefix="exchange-buffer"
                )
            except Exception:
                for name in target_links:
                    try:
                        (folder / name).unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            old_source_files = list(source.files)
            old_rows = current.rows
            old_bytes = current.file_bytes
            current.files = target_links
            current.rows = rows
            current.file_bytes = target_bytes
            source.files = source_links
            self.catalog._touch(current)
            self.catalog._touch(table)
            self.catalog._touch(source)
            try:
                self.catalog._persist()
            except Exception:
                current.files = old_files
                current.rows = old_rows
                current.file_bytes = old_bytes
                source.files = old_source_files
                for name in target_links:
                    try:
                        (folder / name).unlink(missing_ok=True)
                    except OSError:
                        pass
                for name in source_links:
                    try:
                        (source_folder / name).unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            if self.catalog.can_delete_data():
                for path in [*source_paths, *old_paths]:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning(
                            "catalog: cannot remove exchanged original file %s: %s",
                            path,
                            exc,
                        )
            else:
                log.info(
                    "catalog: active readers retain exchanged original files"
                )
            return None

        if command.action == "truncate":
            old_files: list[Path] = []
            if folder.is_dir():
                old_files.extend(folder.glob("*.parquet"))
            for name in list(current.files):
                path = folder / name
                if path not in old_files:
                    old_files.append(path)
            current.files = []
            current.rows = 0
            current.file_bytes = 0
            self.catalog._touch(current)
            self.catalog._touch(table)
            # The manifest must be empty before old files are removed.
            self.catalog._persist()
            if self.catalog.can_delete_data():
                for path in old_files:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning(
                            "catalog: cannot remove truncated partition file %s: %s",
                            path,
                            exc,
                        )
            else:
                log.info(
                    "catalog: active readers retain truncated partition files"
                )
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
            move_intent = None
            if folder.is_dir():
                self.catalog.assert_no_active_readers(
                    "DETACH PARTITION"
                )
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CatalogError(
                        f"cannot create DETACH target parent '{target.parent}': {exc}"
                    ) from exc
                move_intent = self.catalog.moves.new_intent(
                    kind="detach_partition",
                    table_id=table.id,
                    partition_id=current.id,
                    source_path=folder,
                    target_path=target,
                )
                self.catalog.moves.begin(move_intent)
                try:
                    self.catalog.moves.rename(move_intent)
                except Exception:
                    try:
                        self.catalog.moves.abort(move_intent.operation_id)
                    except Exception:
                        log.exception("catalog: cannot clear failed partition DETACH intent")
                    raise

            try:
                table.partitions.remove(current)
                self.catalog._remove_entity(current)
                self.catalog._touch(table)
                if move_intent is not None:
                    self.catalog._commit_move_changes(move_intent.operation_id)
                else:
                    self.catalog._persist()
            except Exception as exc:
                if move_intent is not None:
                    try:
                        self.catalog.moves.rollback(move_intent)
                        self.catalog.moves.abort(move_intent.operation_id)
                    except Exception:
                        log.exception(
                            "catalog: partition DETACH metadata failed and "
                            "folder rollback failed"
                        )
                raise CatalogError(
                    f"cannot remove partition metadata: {exc}"
                ) from exc

            if move_intent is not None:
                self.catalog.publish()
            return None

        if command.action == "drop":
            self.catalog.assert_no_active_readers("DROP PARTITION")
            table.partitions.remove(current)
            self.catalog._remove_entity(current)
            self.catalog._touch(table)
            # Commit the catalog change before deleting the folder.
            self.catalog._persist()
            if self.catalog.can_delete_data() and folder.is_dir():
                try:
                    shutil.rmtree(folder)
                except OSError as exc:
                    log.warning(
                        "catalog: cannot remove partition folder %s: %s",
                        folder,
                        exc,
                    )
            elif folder.is_dir():
                log.info(
                    "catalog: active readers retain dropped partition folder %s",
                    folder,
                )
            return None

        raise CatalogError(f"unsupported partition action '{command.action}'")

    def _alter_partition_policy(
        self,
        command: AlterPartitionPolicy,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, table_name = self.catalog._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, table_name)
        if table is None:
            raise CatalogError(
                f"table '{schema.name}.{table_name}' does not exist"
            )
        self.catalog._require_object_owner(user, table, "partition policy")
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
        self.catalog._touch(table)
        self.catalog._persist()
        return None

    def _planned_auto_partition(
        self,
        table,
        data_type: str,
        value,
    ):
        """Build (but do not add/persist) an auto RANGE partition."""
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
        return PartitionMetadata(
            table_id=table.id,
            name=entry["name"],
            directory=f"partitions/{entry['name']}",
            state="active",
            lower=canonical_value(entry["lower"], data_type),
            upper=canonical_value(entry["upper"], data_type),
        )

    def _auto_create_partition(
        self,
        table,
        database,
        schema,
        data_type: str,
        value,
    ):
        partition = self._planned_auto_partition(table, data_type, value)
        if partition is None:
            return None
        table.add_partition(partition)
        folder = self._partition_folder(database, schema, table, partition)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            table.partitions.remove(partition)
            raise CatalogError(
                f"cannot create partition folder '{folder}': {exc}"
            ) from exc
        self.catalog._touch(table)
        self.catalog._persist()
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
        with self.catalog._lock:
            if self.catalog.has_active_readers():
                log.info(
                    "catalog: active readers defer expired-partition pruning"
                )
                return {"removed": removed}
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
                        expired_folders: list[Path] = []
                        for partition in expired:
                            folder = self._partition_folder(
                                database, schema, table, partition
                            )
                            if folder.is_dir():
                                expired_folders.append(folder)
                            table.partitions.remove(partition)
                            self.catalog._remove_entity(partition)
                            removed.append(
                                {
                                    "database": database.name,
                                    "schema": schema.name,
                                    "table": table.name,
                                    "partition": partition.name,
                                }
                            )
                        self.catalog._touch(table)
                        # Remove catalog references first; deletion is garbage
                        # collection and must not precede the manifest commit.
                        self.catalog._persist()
                        if self.catalog.can_delete_data():
                            for folder in expired_folders:
                                try:
                                    shutil.rmtree(folder)
                                except OSError as exc:
                                    log.warning(
                                        "catalog: cannot remove expired "
                                        "partition folder %s: %s",
                                        folder,
                                        exc,
                                    )
                        else:
                            log.info(
                                "catalog: active readers retain expired "
                                "partition folders"
                            )
        return {"removed": removed}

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
            subset = data.take(pa.array(indices, type=pa.int64()))
            try:
                FileStore.write_parquet_atomic(
                    subset,
                    destination,
                    compression=self.catalog.parquet_compression,
                )
            except Exception as exc:
                raise CatalogError(
                    f"cannot write partition parquet '{destination}': {exc}"
                ) from exc
            if file_name not in partition.files:
                partition.files.append(file_name)
            partition.rows += subset.num_rows
            partition.file_bytes += destination.stat().st_size
            written.append(file_name)
            self.catalog._touch(partition)

        self.catalog._touch(table)
        self.catalog._persist()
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

    def commit_partitioned_ingest(
        self,
        parts: list[str],
        groups: list[dict],
        *,
        column_count: int = 0,
        database_hint: str | None = None,
        user: str | None = None,
        mode: str = "append",
        operation_id: str | None = None,
    ) -> dict:
        """Commit worker-prepared partition files atomically."""
        if mode != "append":
            raise CatalogError(
                "overwrite ingest is not supported for partitioned tables; "
                "use append mode or truncate the target partition first"
            )
        if not groups:
            raise CatalogError("partitioned ingest requires at least one group")
        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(
                parts,
                database_hint,
            )
            table = lookup_name(schema.tables, table_name)
            if table is None:
                raise CatalogError(
                    f"table '{schema.name}.{table_name}' not found"
                )
            if not table.partition_strategy:
                raise CatalogError(
                    "commit_partitioned_ingest requires a partitioned table"
                )
            self.catalog._authorize(user, ("INSERT",), database, schema, table)
            folder = Path(
                table.location
                or (Path(database.location) / schema.name / table_name)
            )
            if is_s3_uri(str(folder)):
                raise CatalogError("external S3 tables are read-only")

            data_type = self._partition_column_type(
                table,
                table.partition_strategy,
            )
            prepared = []
            seen_names = set()
            for group in groups:
                if not isinstance(group, dict):
                    raise CatalogError("partition ingest group must be an object")
                page_name = str(group.get("partition") or "")
                if not page_name or page_name in seen_names:
                    raise CatalogError(
                        f"invalid or duplicate partition group: {page_name!r}"
                    )
                seen_names.add(page_name)
                partition = next(
                    (
                        item
                        for item in table.partitions
                        if item.name == page_name
                    ),
                    None,
                )
                is_new = partition is None
                if is_new:
                    key = group.get("key")
                    if key is None:
                        raise CatalogError(
                            f"partition '{page_name}' needs a key for auto-creation"
                        )
                    try:
                        value = normalize_value(str(key), data_type)
                    except (TypeError, ValueError) as exc:
                        raise CatalogError(
                            f"invalid partition key for '{page_name}': {exc}"
                        ) from exc
                    planned = self._planned_auto_partition(
                        table,
                        data_type,
                        value,
                    )
                    if planned is None:
                        raise CatalogError(
                            f"no partition for partition key {key!r}"
                        )
                    if planned.name != page_name:
                        raise CatalogError(
                            f"partition plan mismatch for '{page_name}'"
                        )
                    partition = planned
                elif partition.state != "active":
                    raise CatalogError(
                        f"partition '{page_name}' is not active"
                    )

                staged_entries = group.get("staged_files") or []
                if not staged_entries:
                    raise CatalogError(
                        f"partition '{page_name}' has no staged files"
                    )
                staged: list[tuple[str, Path]] = []
                for entry in staged_entries:
                    if not isinstance(entry, dict):
                        raise CatalogError("staged file entry must be an object")
                    name = str(entry.get("name") or "")
                    if not name or Path(name).name != name:
                        raise CatalogError(
                            f"invalid staged file name: {name!r}"
                        )
                    path = Path(str(entry.get("path") or ""))
                    if not path.is_file():
                        raise CatalogError(
                            f"staged file does not exist: {path}"
                        )
                    staged.append((name, path))
                existing_files = set(partition.files)
                if any(name in existing_files for name, _path in staged):
                    # Replay of an operation that already reached the
                    # manifest. Drop nothing here; the caller owns staging
                    # cleanup after this RPC returns.
                    continue
                prepared.append(
                    (
                        partition,
                        is_new,
                        int(group.get("rows") or 0),
                        staged,
                    )
                )

            if not prepared:
                return {
                    "database": database.name,
                    "schema": schema.name,
                    "table": table_name,
                    "location": str(folder),
                    "file": None,
                    "files": [],
                    "rows": 0,
                    "columns": column_count,
                    "registered": False,
                    "mode": mode,
                }

            try:
                for partition, is_new, _rows, staged in prepared:
                    if is_new:
                        table.add_partition(partition)
                    partition_folder = self._partition_folder(
                        database,
                        schema,
                        table,
                        partition,
                    )
                    partition_folder.mkdir(parents=True, exist_ok=True)
                    for name, staged_path in staged:
                        final_path = partition_folder / name
                        os.replace(staged_path, final_path)
                        fsync_file(final_path)
                    fsync_directory(partition_folder)
                for partition, is_new, rows, staged in prepared:
                    partition_folder = self._partition_folder(
                        database,
                        schema,
                        table,
                        partition,
                    )
                    partition.files.extend(name for name, _path in staged)
                    partition.rows += rows
                    partition.file_bytes += sum(
                        (partition_folder / name).stat().st_size
                        for name, _path in staged
                    )
                    self.catalog._touch(partition)
                self.catalog._touch(table)
                self.catalog._persist()
            except CatalogError:
                raise
            except Exception as exc:
                raise CatalogError(
                    f"cannot commit staged partition ingest files: {exc}"
                ) from exc

            written = [
                name
                for _partition, _is_new, _rows, staged in prepared
                for name, _path in staged
            ]
            if table.partition_retention:
                self.prune_expired_partitions()
            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "location": str(folder),
                "file": written[0] if len(written) == 1 else None,
                "files": written,
                "rows": sum(rows for _partition, _is_new, rows, _staged in prepared),
                "columns": column_count,
                "registered": False,
                "mode": mode,
            }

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

        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(parts, database_hint)
            table = lookup_name(schema.tables, table_name)
            if table is None:
                raise CatalogError(f"table '{schema.name}.{table_name}' not found")
            if not table.partition_strategy:
                raise CatalogError(
                    "replace_partition_files requires a partitioned table"
                )
            self.catalog._authorize(user, (privilege,), database, schema, table)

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
                        final_path = partition_folder / name
                        os.replace(staged_path, final_path)
                        fsync_file(final_path)
                    fsync_directory(partition_folder)
                for partition, _expected, new_files, _staged, item in prepared:
                    partition.files = list(new_files)
                    partition.rows = int(item.get("rows", 0))
                    partition.file_bytes = int(item.get("file_bytes", 0))
                    self.catalog._touch(partition)
                self.catalog._touch(table)
                self.catalog._persist()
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
        with self.catalog._lock:
            metadata = Metadata.get()
            db = lookup_name(metadata.databases, database)
            schema_obj = lookup_name(db.schemas, schema) if db else None
            table_obj = lookup_name(schema_obj.tables, table) if schema_obj else None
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
            self.catalog._touch(partition)
            self.catalog._touch(table_obj)
            self.catalog._persist()
            return True
