# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog backup and DuckDB-import services.

This is a transitional extraction from CatalogService: the transfer service
owns the workflows while reusing the catalog's low-level operations.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import duckdb

from mdtpdb.catalog.api.commands import CreateDatabase, CreateSchema, RegisterTable
from mdtpdb.catalog.backup_filter import filter_database_backup
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import duckdb_compression
from mdtpdb.sql.text import quote_identifier, quote_string_literal
from mdtpdb.storage.files.store import fsync_directory, fsync_file

if TYPE_CHECKING:
    from mdtpdb.catalog.operations.service import CatalogService


class CatalogTransferService:
    """Backup and DuckDB import workflows."""

    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog

    def backup_metadata(
        self,
        target,
        metadata_db: str | None = None,
        database: str | None = None,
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

        with self.catalog._lock:
            snapshot_version = int(
                self.catalog.repository.current_version()
            )
            connection = self.catalog.repository.con
            source = connection.execute(
                "SELECT current_database()"
            ).fetchone()[0]
            alias = f"_mdp_backup_{uuid4().hex[:12]}"

            try:
                connection.execute(
                    f"ATTACH {quote_string_literal(temp_path)} AS {quote_identifier(alias)}"
                )
                try:
                    connection.execute(
                        "COPY FROM DATABASE "
                        f"{quote_identifier(source)} "
                        f"TO {quote_identifier(alias)}"
                    )
                finally:
                    try:
                        connection.execute(
                            f"DETACH {quote_identifier(alias)}"
                        )
                    except Exception:
                        # Keep the original failure; the temporary file is
                        # removed below.
                        pass
            except Exception:
                temp_path.unlink(missing_ok=True)
                raise
            if database:
                try:
                    filter_database_backup(temp_path, database)
                except Exception:
                    temp_path.unlink(missing_ok=True)
                    raise

        try:
            fsync_file(temp_path)
            os.replace(temp_path, target_path)
            fsync_directory(target_path.parent)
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
            "snapshot_version": snapshot_version,
        }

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
        self.catalog._require_superuser(user, "IMPORT DUCKDB")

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
            return self.catalog.default_schema if source_schema == "main" else source_schema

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
        if self.catalog.default_schema not in target_schemas:
            target_schemas.append(self.catalog.default_schema)
        if "public" in target_schemas and "main" in source_schemas and "public" in source_schemas:
            src.close()
            raise CatalogError(
                "source has both 'main' and 'public' schemas; cannot map both "
                "to the MDTPDB default schema"
            )

        # Resolve the data root from the default database: data/<name>.
        try:
            default_db = self.catalog._database(self.catalog.default_database)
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
                        f"TO '{q_path}' (FORMAT PARQUET, "
                        f"COMPRESSION {duckdb_compression(self.catalog.parquet_compression)})"
                    )
                    fsync_file(target_file)
                    fsync_directory(table_dir)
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

        with self.catalog._lock:
            try:
                self.catalog._create_database(
                    CreateDatabase(name=name, location=str(location)),
                    user=user,
                    persist=False,
                )
                for schema_name in target_schemas:
                    if schema_name == self.catalog.default_schema:
                        continue
                    self.catalog._create_schema(
                        CreateSchema(name=schema_name),
                        database_hint=name,
                        user=user,
                        persist=False,
                    )
                total_rows = 0
                for target, table_name, table_dir, file_name, rows in exported:
                    self.catalog._register_table(
                        RegisterTable(
                            parts=[target, table_name],
                            location=str(table_dir),
                        ),
                        database_hint=name,
                        files=[file_name],
                        user=user,
                        persist=False,
                    )
                    total_rows += int(rows or 0)
                # The whole import becomes visible in one catalog version.
                # If this fails before commit, reload metadata and remove the
                # exported folder; if the commit landed but checkpoint/publish
                # failed, keep the files because the catalog already points at
                # them.
                self.catalog._persist()
            except Exception:
                reload_ok = False
                try:
                    self.catalog.repository.load()
                    reload_ok = True
                except Exception:
                    log.exception(
                        "catalog: failed to reload metadata after failed DuckDB import"
                    )
                    if self.catalog._degraded_reason is None:
                        self.catalog._degraded_reason = (
                            "import metadata reload failed; restart required"
                        )
                if reload_ok and Metadata.get().get_database(name) is None:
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
