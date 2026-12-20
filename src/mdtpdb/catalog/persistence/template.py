# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Empty catalog template and catalog file preparation at startup.

On a new server the user only specifies the metadata database path. If the
file is missing, it is copied from the template
(`config/catalog_template.duckdb`), which already contains all catalog
tables and the schema version marker.

The version distinguishes "an old catalog that must be upgraded" from "a
catalog from a newer version", which cannot be used.
"""

import shutil
from pathlib import Path

import duckdb

from mdtpdb.catalog.persistence.duckdb_repository import DuckDBMetadataRepository

CATALOG_SCHEMA_VERSION = 4
MIN_SUPPORTED_CATALOG_SCHEMA = 3

_CREATE_META_TABLE = """
CREATE TABLE IF NOT EXISTS catalog_meta (
    key VARCHAR PRIMARY KEY,
    value VARCHAR
)
"""


def ensure_meta_table(connection: duckdb.DuckDBPyConnection) -> None:
    """Catalog metadata table (schema version)."""
    connection.execute(_CREATE_META_TABLE)
    connection.execute(
        "INSERT INTO catalog_meta (key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        [str(CATALOG_SCHEMA_VERSION)],
    )


def read_schema_version(connection: duckdb.DuckDBPyConnection) -> int:
    """Catalog schema version; 0 if the marker is missing."""
    try:
        row = connection.execute(
            "SELECT value FROM catalog_meta WHERE key = 'schema_version'"
        ).fetchone()
    except Exception:
        return 0

    if row is None:
        return 0

    try:
        return int(row[0])
    except (TypeError, ValueError):
        return 0


def create_template(path) -> Path:
    """Rebuild the template: an empty DuckDB with all catalog tables."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.exists():
        target.unlink()

    connection = duckdb.connect(str(target))
    try:
        DuckDBMetadataRepository.ensure_catalog_db(connection)
        ensure_meta_table(connection)
    finally:
        connection.close()

    return target


def prepare_catalog(db_path, template_path) -> bool:
    """
    Copy the template to `db_path` if the catalog file does not exist yet.

    Returns True when the catalog was created from the template. If the
    template is missing, returns False: the caller creates an empty catalog.
    """
    target = Path(db_path)
    if target.exists():
        return False

    template = Path(template_path)
    if not template.exists():
        return False

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template, target)
    return True
