# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog-managed table writes, promotions and manifest commits."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pyarrow as pa

from mdtpdb.catalog.api.commands import RegisterTable
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import ColumnMetadata, Metadata
from mdtpdb.sql.text import lookup_name
from mdtpdb.storage.files.store import FileStore, fsync_directory
from mdtpdb.storage.files.s3 import is_s3_uri
from mdtpdb.storage.json_types import json_column_names, with_json_columns
from mdtpdb.storage.list_types import (
    list_column_types,
    validate_list_columns,
)

if TYPE_CHECKING:
    from mdtpdb.catalog.operations.service import CatalogService


class CatalogWriteService:
    """Atomic Parquet/manifest workflows for catalog tables."""

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog

    def begin_promotion(
        self,
        parts: list[str],
        database_hint: str | None = None,
        user: str | None = None,
        replace: bool = False,
        if_not_exists: bool = False,
        operation_id: str | None = None,
    ) -> dict:
        """
        Prepare a target file for `CREATE TABLE ... AS SELECT`.

        The session process writes parquet directly to `temp_path` and renames
        it to `file_path`; the parent only updates the manifest afterwards, so
        the result is never materialized in the parent process.
        """
        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(parts, database_hint)
            existing = lookup_name(schema.tables, table_name)

            if operation_id and existing is not None:
                candidate = f"part-{operation_id}.parquet"
                if candidate in existing.files:
                    return {
                        "skip": True,
                        "already_applied": True,
                        "database": database.name,
                        "schema": schema.name,
                        "table": table_name,
                        "location": existing.location or "",
                        "rows": 0,
                        "columns": len(existing.columns),
                        "created": False,
                        "mode": "none",
                    }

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

            self.catalog._authorize(user, ("CREATE",), database, schema)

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

            token = operation_id or uuid4().hex[:12]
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
        `finish_promotion` instead: the session process writes parquet itself.catalog.
        """
        if data.num_columns == 0:
            raise CatalogError("cannot create a table without columns")

        state = self.catalog.begin_promotion(
            parts,
            database_hint,
            user=user,
            replace=replace,
            if_not_exists=if_not_exists,
        )
        if state.get("skip"):
            return state

        file_path = Path(state["file_path"])

        try:
            FileStore.write_parquet_atomic(
                data,
                file_path,
                compression=self.catalog.parquet_compression,
            )
            state["rows"] = data.num_rows
            return self.catalog.finish_promotion(state)
        except Exception:
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def finish_promotion(self, state: dict) -> dict:
        """Register the parquet file written by the session process."""
        with self.catalog._lock:
            _, schema, table_name = self.catalog._table_scope(
                state["parts"],
                state["database"],
            )
            existing = lookup_name(schema.tables, table_name)

            if existing is None:
                self.catalog._register_table(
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
                self.catalog.enums.ensure_for_table(
                    self.catalog._database(state["database"]),
                    schema,
                    existing,
                    persist=False,
                )
                self.catalog._persist()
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

    def prepare_ingest(
        self,
        parts: list[str],
        *,
        column_count: int,
        database_hint: str | None = None,
        user: str | None = None,
        mode: str = "append",
        operation_id: str | None = None,
        reject_applied: bool = False,
    ) -> dict:
        """Validate an ingest and return the unique parquet destination.

        The caller writes the parquet file; no manifest change is made here.
        ``commit_ingest`` revalidates the catalog and commits the prepared file.
        Partitioned tables are deliberately reported as ``partitioned: True``
        so callers can use the legacy partitioned path until that path has its
        own prepared/partitioned worker protocol.
        """
        if mode not in ("append", "overwrite"):
            raise CatalogError("mode must be 'append' or 'overwrite'")
        if column_count <= 0:
            raise CatalogError("cannot load a table without columns")

        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(
                parts,
                database_hint,
            )
            existing = lookup_name(schema.tables, table_name)
            if existing is None:
                self.catalog._authorize(user, ("CREATE",), database, schema)
            else:
                self.catalog._authorize(
                    user,
                    ("INSERT",),
                    database,
                    schema,
                    existing,
                )
            if existing is not None and existing.location:
                if is_s3_uri(existing.location):
                    raise CatalogError(
                        "external S3 tables are read-only; ingest into a local table"
                    )
                folder = Path(existing.location)
            else:
                folder = (
                    Path(database.location)
                    / schema.name
                    / table_name
                )

            if reject_applied and operation_id and existing is not None:
                if existing.partition_strategy:
                    prefixes = (
                        f"ingest-{operation_id}-",
                        f"dml-{operation_id}-",
                    )
                    if any(
                        name.startswith(prefixes)
                        for partition in existing.partitions
                        for name in partition.files
                    ):
                        raise CatalogError(
                            "ingest operation already applied; use a new request_id"
                        )
                elif f"dml-{operation_id}.parquet" in existing.files:
                    raise CatalogError(
                        "ingest operation already applied; use a new request_id"
                    )

            if existing is not None and existing.partition_strategy:
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CatalogError(
                        f"cannot create table folder '{folder}': {exc}"
                    ) from exc
                return {
                    "partitioned": True,
                    "parts": list(parts),
                    "database": database.name,
                    "schema": schema.name,
                    "table": table_name,
                    "location": str(folder),
                    "mode": mode,
                    "json_columns": json_column_names(existing.columns),
                    "list_types": list_column_types(existing.columns),
                    "column_types": [
                        column.data_type for column in existing.columns
                    ],
                }

            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CatalogError(
                    f"cannot create table folder '{folder}': {exc}"
                ) from exc

            token = operation_id or uuid4().hex[:12]
            file_name = (
                f"dml-{token}.parquet"
                if operation_id
                else f"part-{token}.parquet"
            )
            return {
                "partitioned": False,
                "parts": list(parts),
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "location": str(folder),
                "file": file_name,
                "file_path": str(folder / file_name),
                "mode": mode,
                "operation_id": operation_id,
                "registered": existing is None,
                "json_columns": (
                    json_column_names(existing.columns)
                    if existing is not None
                    else []
                ),
                "list_types": (
                    list_column_types(existing.columns)
                    if existing is not None
                    else {}
                ),
                "column_types": (
                    [column.data_type for column in existing.columns]
                    if existing is not None
                    else []
                ),
            }

    def commit_ingest(
        self,
        prepared: dict,
        *,
        rows: int,
        column_count: int,
        user: str | None = None,
        mode: str | None = None,
        operation_id: str | None = None,
    ) -> dict:
        """Commit a parquet file prepared by a caller into the table manifest."""
        if prepared.get("partitioned"):
            raise CatalogError(
                "prepared ingest does not support partitioned tables"
            )
        if rows < 0 or column_count < 0:
            raise CatalogError("ingest counts must be non-negative")
        mode = mode or str(prepared.get("mode") or "append")
        operation_id = operation_id or prepared.get("operation_id")
        if mode not in ("append", "overwrite"):
            raise CatalogError("mode must be 'append' or 'overwrite'")

        parts = list(prepared["parts"])
        database_hint = prepared.get("database")
        folder = str(prepared["location"])
        file_name = str(prepared["file"])
        file_path = Path(prepared["file_path"])
        if file_path.parent.resolve() != Path(folder).resolve():
            raise CatalogError("prepared file is outside the target folder")

        with self.catalog._lock:
            if not file_path.is_file():
                raise CatalogError(
                    f"prepared parquet file does not exist: {file_path}"
                )
            database, schema, table_name = self.catalog._table_scope(
                parts,
                database_hint,
            )
            existing = lookup_name(schema.tables, table_name)
            if existing is None:
                self.catalog._authorize(user, ("CREATE",), database, schema)
            else:
                self.catalog._authorize(
                    user,
                    ("INSERT",),
                    database,
                    schema,
                    existing,
                )
            if existing is not None and existing.partition_strategy:
                raise CatalogError(
                    "table became partitioned while preparing ingest; retry"
                )

            registered_now = existing is None
            if registered_now:
                self.catalog._register_table(
                    RegisterTable(parts=parts, location=folder),
                    database_hint,
                    files=[file_name],
                    user=user,
                )
            elif mode == "overwrite":
                if operation_id and list(existing.files) == [file_name]:
                    return {
                        "database": database.name,
                        "schema": schema.name,
                        "table": table_name,
                        "location": folder,
                        "file": file_name,
                        "rows": rows,
                        "columns": column_count,
                        "registered": False,
                        "mode": mode,
                        "already_applied": True,
                    }
                existing.files = [file_name]
                self.catalog._persist()
            else:
                if operation_id and file_name in existing.files:
                    return {
                        "database": database.name,
                        "schema": schema.name,
                        "table": table_name,
                        "location": folder,
                        "file": file_name,
                        "rows": rows,
                        "columns": column_count,
                        "registered": False,
                        "mode": mode,
                        "already_applied": True,
                    }
                if existing.files:
                    if file_name not in existing.files:
                        existing.files.append(file_name)
                        self.catalog._touch(existing)
                else:
                    # External table (a ready dataset folder): the first
                    # ingest switches it to managed mode with a manifest.
                    existing.files = sorted(
                        path.name for path in Path(folder).glob("*.parquet")
                    )
                self.catalog._persist()

            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "location": folder,
                "file": file_name,
                "rows": rows,
                "columns": column_count,
                "registered": registered_now,
                "mode": mode,
            }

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
        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(parts, database_hint)

            existing = lookup_name(schema.tables, table_name)
            target_list_types = (
                list_column_types(existing.columns)
                if existing is not None
                else {}
            )
            if existing is None:
                self.catalog._authorize(user, ("CREATE",), database, schema)
            else:
                self.catalog._authorize(user, ("INSERT",), database, schema, existing)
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
                return self.catalog._ingest_partitioned(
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
        if target_list_types:
            validate_list_columns(data, target_list_types)

        # Write to a temporary file and rename: readers and registration
        # never see a partially written parquet file.
        try:
            FileStore.write_parquet_atomic(
                data,
                file_path,
                compression=self.catalog.parquet_compression,
            )
        except Exception as exc:
            raise CatalogError(
                f"cannot write parquet '{file_path}': {exc}"
            ) from exc

        # The manifest is updated under the lock against fresh catalog state:
        # parallel ingests into one table do not lose files.
        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(parts, database_hint)
            existing = lookup_name(schema.tables, table_name)

            registered_now = existing is None
            if registered_now:
                self.catalog._register_table(
                    RegisterTable(parts=parts, location=str(folder)),
                    database_hint,
                    files=[file_path.name],
                    user=user,
                )
            elif mode == "overwrite":
                existing.files = [file_path.name]
                self.catalog._persist()
            else:
                if existing.files:
                    if file_path.name not in existing.files:
                        existing.files.append(file_path.name)
                        self.catalog._touch(existing)
                else:
                    # External table (a ready dataset folder): the first
                    # ingest switches it to managed mode with a manifest.
                    existing.files = sorted(
                        path.name for path in folder.glob("*.parquet")
                    )
                self.catalog._persist()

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

        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(parts, database_hint)
            table = lookup_name(schema.tables, table_name)
            if table is None:
                raise CatalogError(f"table '{schema.name}.{table_name}' not found")
            if not table.files:
                raise CatalogError(
                    "permanent DML requires a managed table with a file manifest"
                )
            self.catalog._authorize(user, (privilege,), database, schema, table)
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

            final_path = folder / file_name
            data = with_json_columns(
                data,
                json_column_names(table.columns),
            )
            target_list_types = list_column_types(table.columns)
            if target_list_types:
                validate_list_columns(data, target_list_types)
            try:
                FileStore.write_parquet_atomic(
                    data,
                    final_path,
                    compression=self.catalog.parquet_compression,
                )
            except Exception as exc:
                try:
                    final_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise CatalogError(f"cannot write parquet '{final_path}': {exc}") from exc

            table.files = [file_name]
            table.location = str(folder)
            self.catalog._persist()
            return {
                "database": database.name,
                "schema": schema.name,
                "table": table_name,
                "file": file_name,
                "rows": data.num_rows,
            }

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

        with self.catalog._lock:
            database, schema, table_name = self.catalog._table_scope(parts, database_hint)
            table = lookup_name(schema.tables, table_name)
            if table is None:
                raise CatalogError(f"table '{schema.name}.{table_name}' not found")
            if not table.files:
                raise CatalogError(
                    "permanent DML requires a managed table with a file manifest"
                )
            self.catalog._authorize(user, (privilege,), database, schema, table)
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
                fsync_directory(folder)
                table.files = list(new_files)
                table.location = str(folder)
                self.catalog._persist()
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
        with self.catalog._lock:
            metadata = Metadata.get()
            db = lookup_name(metadata.databases, database)
            schema_obj = lookup_name(db.schemas, schema) if db else None
            table_obj = lookup_name(schema_obj.tables, table) if schema_obj else None

            if table_obj is None or not table_obj.files:
                return False

            current = list(table_obj.files)
            replaced = set(merged_from)

            if not replaced.issubset(current):
                return False

            table_obj.files = [
                name for name in current if name not in replaced
            ] + list(merged_to)

            self.catalog._persist()
            return True
