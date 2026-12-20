# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Catalog schema migrations and pre-upgrade backup policy.

The catalog is upgraded in place before the service starts serving requests.
An on-disk catalog older than the current schema is copied aside first; the
copy is a checkpointed standalone DuckDB file and is the supported rollback
artifact when a downgrade to the previous MDTPDB release is required.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository
from mdtpdb.catalog.persistence.template import (
    CATALOG_SCHEMA_VERSION,
    MIN_SUPPORTED_CATALOG_SCHEMA,
    ensure_meta_table,
    read_schema_version,
)
from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.logger import log
from mdtpdb.sql.text import quote_identifier, quote_string_literal
from mdtpdb.storage.files.store import fsync_directory, fsync_file


def backup_catalog_before_migration(
    connection,
    db_path,
    from_version: int,
) -> Path | None:
    """Checkpoint and copy a catalog before changing its schema.

    The backup is a sibling file named
    ``<catalog>.schema<version>-backup-<UTC timestamp>.bak``. It contains only
    the catalog (metadata); managed parquet remains in the data directories.
    """
    if not db_path or str(db_path) == ":memory:":
        return None
    source = Path(db_path)
    if not source.exists():
        return None

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = source.with_name(
        f"{source.name}.schema{int(from_version)}-backup-{stamp}.bak"
    )
    counter = 1
    while target.exists():
        target = source.with_name(
            f"{source.name}.schema{int(from_version)}-backup-"
            f"{stamp}-{counter}.bak"
        )
        counter += 1

    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    source_database = connection.execute(
        "SELECT current_database()"
    ).fetchone()[0]
    alias = f"_mdp_migration_backup_{uuid4().hex[:12]}"
    try:
        connection.execute(
            f"ATTACH {quote_string_literal(str(temporary))} "
            f"AS {quote_identifier(alias)}"
        )
        try:
            connection.execute(
                "COPY FROM DATABASE "
                f"{quote_identifier(source_database)} "
                f"TO {quote_identifier(alias)}"
            )
        finally:
            try:
                connection.execute(f"DETACH {quote_identifier(alias)}")
            except Exception:
                pass
        fsync_file(temporary)
        os.replace(temporary, target)
        fsync_directory(target.parent)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def _has_any_tables(connection) -> bool:
    row = connection.execute(
        "SELECT count(*) FROM information_schema.tables"
    ).fetchone()
    return bool(row and int(row[0] or 0))


def migrate_catalog(connection, db_path) -> dict:
    """Validate and migrate a catalog in place to the current schema.

    Supported upgrades: schema 3 -> schema 4. Catalogs newer than this build
    are rejected. Catalogs older than schema 3 are rejected with an explicit
    message because they need an intermediate release; an empty catalog file
    without a marker is treated as a fresh catalog.
    """
    current = read_schema_version(connection)
    target = CATALOG_SCHEMA_VERSION

    if current > target:
        raise StartupError(
            f"Catalog schema version {current} is newer than supported "
            f"{target}: upgrade mdtpdb"
        )
    if current == 0 and _has_any_tables(connection):
        raise StartupError(
            "Catalog schema marker is missing; restore a known catalog "
            "backup or recreate the catalog"
        )
    if 0 < current < MIN_SUPPORTED_CATALOG_SCHEMA:
        raise StartupError(
            f"Catalog schema version {current} is older than supported "
            f"{MIN_SUPPORTED_CATALOG_SCHEMA}; upgrade through an intermediate "
            "release or restore a backup"
        )

    backup = None
    if current > 0 and current < target:
        try:
            backup = backup_catalog_before_migration(
                connection,
                db_path,
                current,
            )
        except Exception as exc:
            raise StartupError(
                "Cannot create a pre-migration catalog backup before "
                f"upgrading schema {current} -> {target}: {exc}"
            ) from exc
        if backup is not None:
            log.info(
                "catalog: pre-migration backup of schema %d saved to '%s'",
                current,
                backup,
            )

    created, altered = DuckDBMetadataRepository.ensure_catalog_db(connection)
    ensure_meta_table(connection)
    if current != target:
        log.info(
            "catalog: migrated schema %d -> %d",
            current,
            target,
        )
    return {
        "from_version": current,
        "to_version": target,
        "backup": str(backup) if backup is not None else None,
        "created": created,
        "altered": altered,
    }
