# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server prerequisites for SQLAlchemy Core/psycopg compatibility."""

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
    name = "sqlalchemy_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    admin.close()
    return name


def test_parameterized_select_on_user_table(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE public.sa_items AS "
            "SELECT * FROM (VALUES (1, 'a'), (2, 'b'), (3, 'c')) AS t(id, name)"
        )
        query = (
            "SELECT count(*) FROM public.sa_items WHERE id >= %s AND name = %s"
        )
        assert conn.execute(query, (2, "b")).fetchone() == (1,)
        assert conn.execute(query, (2, "b"), prepare=True).fetchone() == (1,)
        for _ in range(6):
            assert conn.execute(query, (2, "b")).fetchone() == (1,)


def test_savepoint_transaction_commands_are_accepted(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute("BEGIN")
        assert conn.execute("SAVEPOINT sp1").statusmessage == "SAVEPOINT"
        assert conn.execute("ROLLBACK TO SAVEPOINT sp1").statusmessage == "ROLLBACK"
        assert conn.execute("RELEASE SAVEPOINT sp1").statusmessage == "RELEASE"
        assert conn.execute("COMMIT").statusmessage == "COMMIT"


def test_deallocate_all_command_tag(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        assert conn.execute("DEALLOCATE ALL").statusmessage == "DEALLOCATE"


def test_pg_backend_pid_is_a_stable_session_id(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        first = conn.execute("SELECT pg_backend_pid()").fetchone()[0]
        second = conn.execute("SELECT pg_backend_pid()").fetchone()[0]

        assert isinstance(first, str)
        assert first
        assert second == first


def test_schema_qualified_columns_and_table_qualifiers(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.execute(
            "CREATE TABLE public.sa_alias AS "
            "SELECT * FROM (VALUES (1, 'a')) AS t(id, name)"
        )
        assert conn.execute(
            "SELECT public.sa_alias.id, public.sa_alias.name "
            "FROM public.sa_alias"
        ).fetchall() == [(1, "a")]
        assert conn.execute(
            "SELECT sa_alias.id FROM public.sa_alias"
        ).fetchall() == [(1,)]
