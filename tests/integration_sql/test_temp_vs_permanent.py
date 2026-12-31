"""Temporary vs permanent table SQL-surface tests.

The two DML paths intentionally have different capabilities: TEMP tables use
native DuckDB DML, catalog tables use the async queue.  This file also guards
name resolution: an unqualified TEMP name shadows the catalog relation for
SELECT and DML, while a schema-qualified name still targets the catalog table.
"""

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
    server = LiveServer(max_sessions=4)
    try:
        server.start()
        yield server
    finally:
        server.close()


def _database(server):
    admin = server.connect_admin()
    admin.autocommit = True
    name = "tmp_perm_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    admin.close()
    return name


def test_temp_and_permanent_dml_surfaces_differ(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute("CREATE TABLE public.perm (id INT, v TEXT)")

        # Native DuckDB DML on TEMP: RETURNING and ON CONFLICT work.
        conn.execute("CREATE TEMP TABLE tmp_native (id INT PRIMARY KEY, v TEXT)")
        returned = conn.execute(
            "INSERT INTO tmp_native VALUES (1, 'a') RETURNING id"
        ).fetchall()
        assert returned == [(1,)]
        conn.execute(
            "INSERT INTO tmp_native VALUES (1, 'b') "
            "ON CONFLICT (id) DO UPDATE SET v = excluded.v"
        )
        assert conn.execute(
            "SELECT id, v FROM tmp_native"
        ).fetchall() == [(1, "b")]
        assert conn.execute(
            "DELETE FROM tmp_native WHERE id = 1 RETURNING id"
        ).fetchall() == [(1,)]

        # Permanent DML rejects the same native-only constructs.
        for sql in (
            "INSERT INTO public.perm VALUES (1, 'a') RETURNING id",
            "INSERT INTO public.perm VALUES (1, 'a') "
            "ON CONFLICT (id) DO NOTHING",
        ):
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(sql)
            assert exc.value.sqlstate == "0A000"

        queued = conn.execute(
            "INSERT INTO public.perm VALUES (1, 'a')"
        ).fetchone()
        assert queued[0] == "queued"
        assert queued[2] == "insert"
        waited = conn.execute(
            "INSERT INTO public.perm VALUES (2, 'b') WAIT 10"
        ).fetchone()
        assert waited[0] == "succeeded"
        assert waited[4] == 1
        deleted = conn.execute(
            "DELETE FROM public.perm WHERE id = 1 WAIT 10"
        ).fetchone()
        assert deleted[0] == "succeeded"
        assert conn.execute(
            "SELECT id FROM public.perm ORDER BY id"
        ).fetchall() == [(2,)]


def test_temp_shadows_permanent_for_unqualified_names(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE public.shadow AS "
            "SELECT 1 AS id, 'perm'::VARCHAR AS v"
        )

        conn.execute("CREATE TEMP TABLE shadow (id INT, v TEXT)")
        conn.execute("INSERT INTO shadow VALUES (9, 'temp')")

        # Unqualified SELECT and DML use the session TEMP table.
        assert conn.execute("SELECT id, v FROM shadow").fetchall() == [
            (9, "temp")
        ]
        conn.execute("UPDATE shadow SET v = 'temp2' WHERE id = 9")
        conn.execute("INSERT INTO shadow VALUES (10, 'temp3')")
        conn.execute("DELETE FROM shadow WHERE id = 9")
        assert conn.execute(
            "SELECT id, v FROM shadow ORDER BY id"
        ).fetchall() == [(10, "temp3")]

        # The schema-qualified catalog table is still addressable.
        assert conn.execute(
            "SELECT id, v FROM public.shadow"
        ).fetchall() == [(1, "perm")]
        updated = conn.execute(
            "UPDATE public.shadow SET v = 'perm2' WHERE id = 1 WAIT 10"
        ).fetchone()
        assert updated[0] == "succeeded"
        assert conn.execute(
            "SELECT id, v FROM public.shadow"
        ).fetchall() == [(1, "perm2")]

        # DROP of the unqualified name drops TEMP, not the catalog table.
        conn.execute("DROP TABLE shadow")
        assert conn.execute(
            "SELECT id, v FROM shadow"
        ).fetchall() == [(1, "perm2")]
        assert conn.execute(
            "SELECT id, v FROM public.shadow"
        ).fetchall() == [(1, "perm2")]


def test_permanent_dml_qualified_target_and_subqueries(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute("CREATE TABLE public.items (id INT, v TEXT)")
        conn.execute(
            "INSERT INTO public.items VALUES (1, 'a'), (2, 'b'), (3, 'c') "
            "WAIT 10"
        )

        conn.execute(
            "UPDATE public.items SET v = 'A' "
            "WHERE public.items.id = 1 WAIT 10"
        )
        assert conn.execute(
            "SELECT v FROM public.items WHERE id = 1"
        ).fetchall() == [("A",)]

        conn.execute("DELETE FROM public.items WHERE public.items.id = 3 WAIT 10")
        conn.execute(
            "DELETE FROM public.items "
            "WHERE public.items.id IN "
            "(SELECT public.items.id FROM public.items WHERE public.items.id = 2) "
            "WAIT 10"
        )
        assert conn.execute(
            "SELECT id FROM public.items ORDER BY id"
        ).fetchall() == [(1,)]

        # USING with a qualified target reference.
        conn.execute(
            "DELETE FROM public.items USING public.items AS q "
            "WHERE public.items.id = q.id AND q.id = 1 WAIT 10"
        )
        assert conn.execute("SELECT id FROM public.items").fetchall() == []


def test_commented_permanent_dml_with_wait(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute("CREATE TABLE public.commented (id INT, v TEXT)")
        conn.execute(
            "INSERT INTO public.commented VALUES (1, 'a'), (2, 'b') WAIT 10"
        )
        result = conn.execute(
            "-- DBeaver-style leading comment\n"
            "DELETE FROM public.commented WHERE id = 1 WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        result = conn.execute(
            "/* block comment */ UPDATE public.commented "
            "SET v = 'B' WHERE id = 2 WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert conn.execute(
            "SELECT id, v FROM public.commented ORDER BY id"
        ).fetchall() == [(2, "B")]


def test_temp_tables_disappear_but_permanent_tables_persist(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute("CREATE TEMP TABLE session_only AS SELECT 1 AS id")
        conn.execute("CREATE TABLE public.persistent AS SELECT 1 AS id")
        assert conn.execute("SELECT id FROM session_only").fetchall() == [(1,)]
        assert conn.execute("SELECT id FROM public.persistent").fetchall() == [(1,)]

    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        with pytest.raises(psycopg.Error):
            conn.execute("SELECT id FROM session_only")
        assert conn.execute(
            "SELECT id FROM public.persistent"
        ).fetchall() == [(1,)]


def test_create_permanent_table_from_temp_uses_ctas(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TEMP TABLE session_source AS "
            "SELECT g AS id, 'value-' || g AS label "
            "FROM range(3) t(g)"
        )
        conn.execute(
            "CREATE TABLE public.permanent_from_temp AS "
            "SELECT * FROM session_source"
        )
        assert conn.execute(
            "SELECT id, label FROM public.permanent_from_temp ORDER BY id"
        ).fetchall() == [(0, "value-0"), (1, "value-1"), (2, "value-2")]

    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        with pytest.raises(psycopg.Error):
            conn.execute("SELECT * FROM session_source")
        assert conn.execute(
            "SELECT count(*) FROM public.permanent_from_temp"
        ).fetchone()[0] == 3


def test_explain_permanent_dml_reports_async_limitation(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute("CREATE TABLE public.perm_explain (id INT)")
        for statement in (
            "EXPLAIN DELETE FROM public.perm_explain WHERE id = 1",
            "EXPLAIN UPDATE public.perm_explain SET id = 2 WHERE id = 1",
        ):
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(statement)
            assert exc.value.sqlstate == "0A000"
            message = str(exc.value)
            assert "EXPLAIN is not supported for permanent" in message
            assert "asynchronously in the DML queue" in message
            assert "mdp.query_profile_plan_nodes" in message
