from __future__ import annotations

import duckdb
import pytest

from mdtpdb.catalog.persistence import migrations
from mdtpdb.catalog.persistence.duckdb_repository import (
    CHANGE_LOG_TABLE,
    REQUEST_TABLE,
)
from mdtpdb.catalog.persistence.migrations import migrate_catalog
from mdtpdb.catalog.persistence.template import (
    CATALOG_SCHEMA_VERSION,
    create_template,
    read_schema_version,
)
from mdtpdb.runtime.errors import StartupError


def _schema3_catalog(tmp_path):
    path = create_template(tmp_path / "catalog.duckdb")
    con = duckdb.connect(str(path))
    try:
        con.execute(f"DROP TABLE {REQUEST_TABLE}")
        con.execute(f"DROP TABLE {CHANGE_LOG_TABLE}")
        con.execute(
            "UPDATE catalog_meta SET value = '3' "
            "WHERE key = 'schema_version'"
        )
    finally:
        con.close()
    return path


def test_schema3_catalog_is_backed_up_and_migrated(tmp_path):
    path = _schema3_catalog(tmp_path)
    con = duckdb.connect(str(path))
    try:
        result = migrate_catalog(con, path)
        assert result["from_version"] == 3
        assert result["to_version"] == CATALOG_SCHEMA_VERSION
        assert read_schema_version(con) == CATALOG_SCHEMA_VERSION
        assert REQUEST_TABLE in result["created"]
        assert CHANGE_LOG_TABLE in result["created"]

        backup_path = result["backup"]
        assert backup_path is not None
        backup = duckdb.connect(backup_path, read_only=True)
        try:
            assert read_schema_version(backup) == 3
            tables = {
                row[0]
                for row in backup.execute(
                    "SELECT table_name FROM information_schema.tables"
                ).fetchall()
            }
            assert REQUEST_TABLE not in tables
            assert CHANGE_LOG_TABLE not in tables
        finally:
            backup.close()
    finally:
        con.close()


def test_migration_failure_keeps_old_marker_and_creates_no_schema_change(
    tmp_path,
    monkeypatch,
):
    path = _schema3_catalog(tmp_path)

    def fail_backup(*args, **kwargs):
        raise OSError("backup disk full")

    monkeypatch.setattr(
        migrations,
        "backup_catalog_before_migration",
        fail_backup,
    )
    con = duckdb.connect(str(path))
    try:
        with pytest.raises(StartupError, match="pre-migration catalog backup"):
            migrate_catalog(con, path)
        assert read_schema_version(con) == 3
        assert con.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = ?",
            [REQUEST_TABLE],
        ).fetchone()[0] == 0
    finally:
        con.close()


def test_newer_catalog_schema_is_rejected(tmp_path):
    path = create_template(tmp_path / "catalog.duckdb")
    con = duckdb.connect(str(path))
    try:
        con.execute(
            "UPDATE catalog_meta SET value = '5' "
            "WHERE key = 'schema_version'"
        )
        with pytest.raises(StartupError, match="newer than supported"):
            migrate_catalog(con, path)
    finally:
        con.close()


def test_unsupported_old_schema_is_rejected(tmp_path):
    path = _schema3_catalog(tmp_path)
    con = duckdb.connect(str(path))
    try:
        con.execute(
            "UPDATE catalog_meta SET value = '2' "
            "WHERE key = 'schema_version'"
        )
        with pytest.raises(StartupError, match="older than supported"):
            migrate_catalog(con, path)
    finally:
        con.close()


def test_empty_catalog_file_can_be_initialized(tmp_path):
    path = tmp_path / "empty.duckdb"
    con = duckdb.connect(str(path))
    try:
        result = migrate_catalog(con, path)
        assert result["from_version"] == 0
        assert result["backup"] is None
        assert read_schema_version(con) == CATALOG_SCHEMA_VERSION
    finally:
        con.close()
