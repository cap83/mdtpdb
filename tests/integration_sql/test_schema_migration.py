"""Live-server catalog schema migration and rollback-backup regression."""

from __future__ import annotations

import duckdb
import os
import pytest

psycopg = pytest.importorskip("psycopg")

if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
    pytest.skip(
        "self-started server tests are disabled for external-only CI",
        allow_module_level=True,
    )

from mdtpdb.catalog.persistence.duckdb_repository import (
    CHANGE_LOG_TABLE,
    REQUEST_TABLE,
)
from mdtpdb.catalog.persistence.template import (
    CATALOG_SCHEMA_VERSION,
    create_template,
    read_schema_version,
)

from live_server import LiveServer

pytestmark = pytest.mark.integration


def test_schema3_catalog_is_migrated_with_rollback_backup():
    server = LiveServer(max_sessions=2)
    try:
        catalog = server.root / "system.db"
        create_template(catalog)
        con = duckdb.connect(str(catalog))
        try:
            con.execute(f"DROP TABLE {REQUEST_TABLE}")
            con.execute(f"DROP TABLE {CHANGE_LOG_TABLE}")
            con.execute(
                "UPDATE catalog_meta SET value = '3' "
                "WHERE key = 'schema_version'"
            )
        finally:
            con.close()

        server.start()
        backups = sorted(server.root.glob("system.db.schema3-backup-*.bak"))
        assert len(backups) == 1
        with duckdb.connect(str(backups[0]), read_only=True) as backup:
            assert read_schema_version(backup) == 3

        with server.connect_admin() as conn:
            conn.execute("CREATE TABLE public.migrated (id BIGINT)")
            conn.execute("INSERT INTO public.migrated VALUES (1) WAIT 10")
            assert conn.execute(
                "SELECT count(*) FROM public.migrated"
            ).fetchone()[0] == 1
        server.stop()
        current = duckdb.connect(str(catalog), read_only=True)
        try:
            assert read_schema_version(current) == CATALOG_SCHEMA_VERSION
        finally:
            current.close()
    finally:
        server.close()
