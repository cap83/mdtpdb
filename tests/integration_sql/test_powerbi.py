# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Power BI / Npgsql type-discovery compatibility tests."""

from __future__ import annotations

import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        yield server
    finally:
        server.close()


def _database(server):
    admin = server.connect_admin()
    admin.autocommit = True
    name = "powerbi_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    admin.close()
    return name


def test_npgsql_unqualified_type_discovery_query(live_server):
    """Npgsql/Power BI loads types from unqualified pg_* relations."""
    database = _database(live_server)
    query = """
        /** Load all supported types **/
        SELECT ns.nspname, a.typname, a.oid, a.typrelid, a.typbasetype,
        CASE WHEN pg_proc.proname='array_recv' THEN 'a' ELSE a.typtype END AS type,
        CASE
          WHEN pg_proc.proname='array_recv' THEN a.typelem
          WHEN a.typtype='r' THEN rngsubtype
          ELSE 0
        END AS elemoid,
        CASE
          WHEN pg_proc.proname IN ('array_recv','oidvectorrecv') THEN 3
          WHEN a.typtype='r' THEN 2
          WHEN a.typtype='d' THEN 1
          ELSE 0
        END AS ord
        FROM pg_type AS a
        JOIN pg_namespace AS ns ON (ns.oid = a.typnamespace)
        JOIN pg_proc ON pg_proc.oid = a.typreceive
        LEFT OUTER JOIN pg_class AS cls ON (cls.oid = a.typrelid)
        LEFT OUTER JOIN pg_type AS b ON (b.oid = a.typelem)
        LEFT OUTER JOIN pg_class AS elemcls ON (elemcls.oid = b.typrelid)
        LEFT OUTER JOIN pg_range ON (pg_range.rngtypid = a.oid)
        WHERE
          a.typtype IN ('b', 'r', 'e', 'd') OR
          (a.typtype = 'c' AND cls.relkind='c') OR
          (pg_proc.proname='array_recv' AND (
            b.typtype IN ('b', 'r', 'e', 'd') OR
            (b.typtype = 'p' AND b.typname IN ('record', 'void')) OR
            (b.typtype = 'c' AND elemcls.relkind='c')
          )) OR
          (a.typtype = 'p' AND a.typname IN ('record', 'void'))
        ORDER BY ord
    """
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        rows = conn.execute(query).fetchall()
    assert len(rows) > 100
    assert any(row[0] == "pg_catalog" for row in rows)


def test_powerbi_dollar_table_alias_is_not_a_bind_placeholder(live_server):
    """A quoted "$Table" alias must not route the query to DataFusion."""
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE public.dollar_alias_test AS "
            "SELECT 1.5::DOUBLE AS price"
        )
        rows = conn.execute(
            'SELECT sum("rows"."a0") AS "a0" '
            'FROM (SELECT "_"."price" AS "price", abs("_"."price") AS "a0" '
            'FROM (SELECT "price" FROM "public"."dollar_alias_test" "$Table") "_") "rows"'
        ).fetchall()
    assert rows == [(1.5,)]


def test_powerbi_discard_all_session_setup(live_server):
    """Power BI/Npgsql issues DISCARD ALL during connection setup."""
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        for statement in (
            "DISCARD ALL",
            "DISCARD PLANS",
            "DISCARD TEMP",
            "DISCARD TEMPORARY",
            "DISCARD SEQUENCES",
        ):
            result = conn.execute(statement)
            assert result.statusmessage == statement
            result.close()
