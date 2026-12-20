# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Validation and file copying for buffer-backed partition replacement."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

import duckdb
from sqlglot import exp

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import PartitionMetadata, TableMetadata
from mdtpdb.catalog.partitioning import normalize_value, type_name
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.text import lookup_name, quote_identifier
from mdtpdb.storage.files.s3 import is_s3_uri
from mdtpdb.storage.files.store import fsync_directory, fsync_file


class CatalogPartitionSource:
    """Resolve a staging table and turn its files into a target partition."""

    def __init__(self, catalog) -> None:
        self.catalog = catalog

    def resolve(
        self,
        database,
        target_table: TableMetadata,
        command,
        user: str | None,
    ) -> tuple[TableMetadata, Path, list[Path]]:
        if not command.source_parts:
            raise CatalogError(
                f"{command.action.upper()} PARTITION requires FROM TABLE <source>"
            )
        source_database, source_schema, source_name = self.catalog._table_scope(
            command.source_parts, database.name
        )
        if source_database.name != database.name:
            raise CatalogError("source table must be in the same database")
        source = lookup_name(source_schema.tables, source_name)
        if source is None:
            raise CatalogError(
                f"source table '{source_schema.name}.{source_name}' does not exist"
            )
        if source is target_table:
            raise CatalogError("source table must differ from the partition owner")
        if source.partition_strategy:
            raise CatalogError(
                "source table must be an unpartitioned managed table"
            )
        if is_s3_uri(str(source.location or "")):
            raise CatalogError("source S3 tables are read-only")
        if not source.files:
            raise CatalogError(
                "source table must be a managed table with a file manifest"
            )
        self.catalog._authorize(
            user, ("SELECT",), source_database, source_schema, source
        )
        if [
            (column.name.lower(), type_name(column.data_type))
            for column in source.columns
        ] != [
            (column.name.lower(), type_name(column.data_type))
            for column in target_table.columns
        ]:
            raise CatalogError(
                "source and target table columns must match exactly"
            )
        source_folder = Path(
            source.location
            or (Path(database.location) / source_schema.name / source.name)
        )
        paths = [source_folder / name for name in source.files]
        missing = [str(path) for path in paths if not path.is_file()]
        if missing:
            raise CatalogError(
                "source files are missing: " + ", ".join(missing[:3])
            )
        return source, source_folder, paths

    def validate_rows(
        self,
        target_table: TableMetadata,
        source_paths: list[Path],
        partition: PartitionMetadata,
    ) -> int:
        column = next(
            (
                item
                for item in target_table.columns
                if item.name.lower()
                == (target_table.partition_column or "").lower()
            ),
            None,
        )
        if column is None:
            raise CatalogError(
                f"partition column '{target_table.partition_column}' does not exist"
            )
        data_type = column.data_type
        key_sql = quote_identifier(column.name)
        read_sql = "read_parquet([{}])".format(
            ", ".join(
                exp.Literal.string(str(path)).sql(dialect=MdtpDuckDB)
                for path in source_paths
            )
        )
        connection = duckdb.connect(":memory:")
        try:
            count = connection.execute(
                f"SELECT count(*) FROM {read_sql}"
            ).fetchone()[0]
            if not count:
                raise CatalogError("source table is empty")
            if target_table.partition_strategy == "range":
                minimum, maximum, nulls = connection.execute(
                    f"SELECT min({key_sql}), max({key_sql}), "
                    f"count(*) FILTER (WHERE {key_sql} IS NULL) "
                    f"FROM {read_sql}"
                ).fetchone()
                if nulls:
                    raise CatalogError("source partition key contains NULL values")
                low = normalize_value(partition.lower, data_type)
                high = normalize_value(partition.upper, data_type)
                if low is None or high is None:
                    raise CatalogError("target partition has invalid RANGE bounds")
                for value in (minimum, maximum):
                    normalized = normalize_value(value, data_type)
                    if (
                        normalized is None
                        or normalized < low
                        or normalized >= high
                    ):
                        raise CatalogError(
                            "source rows do not fit the target partition bounds"
                        )
            elif target_table.partition_strategy == "list":
                allowed = {
                    normalize_value(value, data_type)
                    for value in (partition.values or [])
                }
                rows = connection.execute(
                    f"SELECT DISTINCT {key_sql} FROM {read_sql}"
                ).fetchall()
                for (value,) in rows:
                    if value is None:
                        raise CatalogError(
                            "source partition key contains NULL values"
                        )
                    if normalize_value(value, data_type) not in allowed:
                        raise CatalogError(
                            "source rows do not fit the target partition values"
                        )
            else:
                raise CatalogError("target table is not partitioned")
        finally:
            connection.close()
        return int(count)

    def copy_files(
        self,
        source_paths: list[Path],
        partition_folder: Path,
    ) -> tuple[list[str], int]:
        token = uuid4().hex[:12]
        names: list[str] = []
        total = 0
        try:
            partition_folder.mkdir(parents=True, exist_ok=True)
            for index, source_path in enumerate(source_paths):
                name = f"replace-{token}-{index:03d}.parquet"
                destination = partition_folder / name
                temporary = partition_folder / f".{name}.tmp"
                shutil.copy2(source_path, temporary)
                os.replace(temporary, destination)
                fsync_file(destination)
                names.append(name)
                total += destination.stat().st_size
            fsync_directory(partition_folder)
        except OSError as exc:
            for path in partition_folder.glob(f"replace-{token}-*.parquet"):
                try:
                    path.unlink()
                except OSError:
                    pass
            raise CatalogError(
                f"cannot copy source files into partition '{partition_folder}': {exc}"
            ) from exc
        return names, total

    def link_files(
        self,
        source_paths: list[Path],
        partition_folder: Path,
        *,
        prefix: str = "exchange",
    ) -> tuple[list[str], int]:
        """Create hard links without copying parquet bytes.

        Hard links are directory entries pointing at the same inode.  They are
        therefore only possible when source and target live on one filesystem;
        an ``EXDEV``/unsupported error is reported instead of falling back to
        a slow byte copy.
        """
        token = uuid4().hex[:12]
        names: list[str] = []
        total = 0
        try:
            partition_folder.mkdir(parents=True, exist_ok=True)
            for index, source_path in enumerate(source_paths):
                name = f"{prefix}-{token}-{index:03d}.parquet"
                destination = partition_folder / name
                os.link(source_path, destination)
                names.append(name)
                total += destination.stat().st_size
            fsync_directory(partition_folder)
        except OSError as exc:
            for name in names:
                try:
                    (partition_folder / name).unlink(missing_ok=True)
                except OSError:
                    pass
            raise CatalogError(
                "cannot hard-link partition files; source and target must be "
                f"on the same filesystem: {exc}"
            ) from exc
        return names, total
