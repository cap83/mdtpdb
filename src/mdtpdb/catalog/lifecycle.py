"""Destructive catalog lifecycle operations: truncate, detach and drop."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import duckdb

from mdtpdb.catalog.errors import CatalogError
from mdtpdb.catalog.metadata import Metadata
from mdtpdb.core.logger import log
from mdtpdb.core.sqltext import lookup_name, quote_identifier
from mdtpdb.storage.files import FileStore
from mdtpdb.storage.s3 import is_s3_uri

if TYPE_CHECKING:
    from mdtpdb.catalog.service import CatalogService


class CatalogLifecycleService:
    """Truncate, detach and drop workflows."""

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog

    def _truncate_table(
        self,
        command: TruncateTable,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        """Replace a managed table with an empty parquet file, without a scan."""
        database, schema, name = self.catalog._table_scope(
            command.parts, database_hint
        )
        table = lookup_name(schema.tables, name)
        if table is None:
            if command.if_exists:
                return None
            raise CatalogError(f"table '{schema.name}.{name}' does not exist")

        self.catalog._authorize(user, ("DELETE",), database, schema, table)
        if table.partition_strategy:
            if is_s3_uri(table.location):
                raise CatalogError("external S3 tables are read-only")
            old_files: list[Path] = []
            for partition in table.partitions:
                folder = self.catalog._partition_folder(database, schema, table, partition)
                if folder.is_dir():
                    old_files.extend(folder.glob("*.parquet"))
                partition.files = []
                partition.rows = 0
                partition.file_bytes = 0
                self.catalog._touch(partition)
            self.catalog._touch(table)
            # Publish the empty manifests first; files are only garbage after
            # the successful catalog commit.
            self.catalog._persist()
            if self.catalog.can_delete_data():
                for path in old_files:
                    try:
                        path.unlink()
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
            FileStore.write_parquet_atomic(
                data,
                staged_path,
                compression=self.catalog.parquet_compression,
            )
            self.catalog.replace_table_files(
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
        self.catalog._require_superuser(user, "DETACH TABLE")
        database, schema, name = self.catalog._table_scope(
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
        self.catalog.assert_no_active_readers("DETACH TABLE")

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CatalogError(
                f"cannot create DETACH target parent '{target.parent}': {exc}"
            ) from exc

        move_intent = self.catalog.moves.new_intent(
            kind="detach_table",
            table_id=table.id,
            source_path=source,
            target_path=target,
        )
        self.catalog.moves.begin(move_intent)
        try:
            self.catalog.moves.rename(move_intent)
        except Exception:
            try:
                self.catalog.moves.abort(move_intent.operation_id)
            except Exception:
                log.exception("catalog: cannot clear failed DETACH intent")
            raise

        try:
            for partition in list(table.partitions):
                self.catalog._remove_entity(partition)
            for column in list(table.columns):
                self.catalog._remove_entity(column)
            schema.tables.pop(table.name, None)
            self.catalog._remove_entity(table)
            self.catalog._commit_move_changes(move_intent.operation_id)
        except Exception as exc:
            # Do not leave the catalog pointing at a moved folder.
            try:
                self.catalog.moves.rollback(move_intent)
                self.catalog.moves.abort(move_intent.operation_id)
            except Exception:
                log.exception(
                    "catalog: DETACH metadata failed and folder rollback failed"
                )
            raise CatalogError(f"cannot remove table metadata: {exc}") from exc

        # Commit happened; publish errors must not roll the folder back.
        self.catalog.publish()
        log.info("catalog: detached table %s.%s.%s to %s", database.name, schema.name, name, target)
        return None
    def _drop(
        self,
        command: Drop,
        database_hint: str | None,
        user: str | None = None,
    ) -> None:
        database, schema, name = self.catalog._table_scope(command.parts, database_hint)

        if command.kind == "view":
            view = lookup_name(schema.views, name)
            if view is None:
                if command.if_exists:
                    return None
                raise CatalogError(f"view '{schema.name}.{name}' does not exist")

            self.catalog._authorize(user, ("DELETE",), database, schema, view)
            schema.views.pop(view.name, None)
            self.catalog._remove_entity(view)
            self.catalog._refresh_identity()
            self.catalog._persist()
            return None

        table = lookup_name(schema.tables, name)
        if table is None:
            if command.if_exists:
                return None
            raise CatalogError(f"table '{schema.name}.{name}' does not exist")

        self.catalog._authorize(user, ("DELETE",), database, schema, table)
        self.catalog.assert_no_active_readers("DROP TABLE")

        for partition in list(table.partitions):
            self.catalog._remove_entity(partition)
        for column in list(table.columns):
            self.catalog._remove_entity(column)

        schema.tables.pop(table.name, None)
        self.catalog._remove_entity(table)

        self.catalog._refresh_identity()
        # Commit the removal before touching the now-unreferenced files. A
        # failure here must never leave catalog rows pointing at deleted data.
        self.catalog._persist()
        self.catalog._remove_data(table)
        return None
    def _remove_data(self, table) -> None:
        """Delete managed table files; leave an external folder untouched."""
        if not (table.files or table.partition_strategy) or not table.location:
            return
        if not self.catalog.can_delete_data():
            log.info(
                "catalog: active readers retain dropped table files for %s",
                table.name,
            )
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
