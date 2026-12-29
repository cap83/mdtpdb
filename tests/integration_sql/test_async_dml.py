"""Asynchronous permanent-table DML queue.

Permanent writes are accepted after syntax/target/permission validation and
executed serially by the parent writer.  ``WAIT`` runs the same queued job but
blocks the client until it finishes; it does not bypass the queue.
"""

from __future__ import annotations

import os
import time
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4)
    try:
        server.start()
        server.connect_admin().close()
        yield server
    finally:
        server.close()


def _db(admin) -> str:
    name = "dml_" + uuid.uuid4().hex[:8]
    admin.execute(f"CREATE DATABASE {name}")
    return name


def _queue_row(admin, operation_id: str):
    return admin.execute(
        "SELECT status, rows_affected, error, error_code "
        f"FROM mdp.dml_queue WHERE operation_id = '{operation_id}'"
    ).fetchone()


def _wait(admin, operation_id: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = _queue_row(admin, operation_id)
        if row is not None and row[0] in (
            "succeeded",
            "failed",
            "cancelled",
        ):
            return row
        time.sleep(0.05)
    raise AssertionError(f"DML job {operation_id} did not finish")


def test_async_insert_update_delete_and_queue_view(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.items AS "
            "SELECT 1 AS id, 'seed'::VARCHAR AS name"
        )
        queued = conn.execute(
            "INSERT INTO public.items VALUES (2, 'two')"
        ).fetchone()
    assert queued[0] == "queued"
    assert queued[1].startswith("dml_")
    assert queued[2] == "insert"
    operation_id = queued[1]

    with live_server.connect(database=db) as admin_conn:
        status, rows, error, code = _wait(admin_conn, operation_id)
    assert (status, rows, error, code) == ("succeeded", 1, None, None)

    with live_server.connect(database=db) as conn:
        assert conn.execute(
            "SELECT id, name FROM public.items ORDER BY id"
        ).fetchall() == [(1, "seed"), (2, "two")]

        update = conn.execute(
            "UPDATE public.items SET name = 'TWO' WHERE id = 2"
        ).fetchone()
        delete = conn.execute(
            "DELETE FROM public.items WHERE id = 1"
        ).fetchone()

    for job, kind in ((update, "update"), (delete, "delete")):
        assert job[0] == "queued"
        assert job[1].startswith("dml_")
        assert job[2] == kind

    with live_server.connect(database=db) as admin_conn:
        assert _wait(admin_conn, update[1])[0] == "succeeded"
        assert _wait(admin_conn, delete[1])[0] == "succeeded"
        assert admin_conn.execute(
            "SELECT count(*) FROM mdp.dml_queue"
        ).fetchone()[0] >= 3

    with live_server.connect(database=db) as conn:
        assert conn.execute(
            "SELECT id, name FROM public.items"
        ).fetchall() == [(2, "TWO")]


def test_per_file_delete_all_and_reinsert(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE TABLE public.empty_after AS SELECT 1 AS id")
        result = conn.execute(
            "DELETE FROM public.empty_after WHERE id = 1 WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert conn.execute(
            "SELECT count(*) FROM public.empty_after"
        ).fetchone()[0] == 0
        result = conn.execute(
            "INSERT INTO public.empty_after VALUES (2) WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert conn.execute(
            "SELECT id FROM public.empty_after"
        ).fetchall() == [(2,)]


def test_insert_select_and_column_lists(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.source_items AS "
            "SELECT 10 AS id, 'ten'::VARCHAR AS name"
        )
        conn.execute(
            "CREATE TABLE public.target_items AS "
            "SELECT 1 AS id, 'one'::VARCHAR AS name"
        )
        result = conn.execute(
            "INSERT INTO public.target_items (id, name) "
            "SELECT id, name FROM public.source_items WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert result[4] == 1
        assert conn.execute(
            "SELECT id, name FROM public.target_items ORDER BY id"
        ).fetchall() == [(1, "one"), (10, "ten")]


def test_wait_runs_same_queue_and_returns_result(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.wait_items AS SELECT 1 AS id"
        )
        result = conn.execute(
            "INSERT INTO public.wait_items VALUES (2) WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert result[1].startswith("dml_")
        assert result[3] == "INSERT completed"
        assert result[4] == 1

        result = conn.execute(
            "UPDATE public.wait_items SET id = 3 WHERE id = 2 WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert result[4] == 1

        result = conn.execute(
            "DELETE FROM public.wait_items WHERE id = 1 WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert result[4] == 1


def test_update_permission_is_required(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    user = "dml_user_" + uuid.uuid4().hex[:6]
    password = "Testpass2!"
    admin.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute(
            "CREATE TABLE public.guarded AS SELECT 1 AS id"
        )
    with live_server.connect(database=db, user=user, password=password) as conn:
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{password}'")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("UPDATE public.guarded SET id = 2")
        assert exc.value.sqlstate == "42501"

    with live_server.connect(database=db) as db_admin:
        db_admin.execute(f"GRANT UPDATE ON TABLE public.guarded TO {user}")

    with live_server.connect(database=db, user=user, password=password) as conn:
        result = conn.execute(
            "UPDATE public.guarded SET id = 2 WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"


def test_dml_wal_reset_is_superuser_only(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    user = "wal_user_" + uuid.uuid4().hex[:6]
    password = "Testpass2!"
    admin.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
    admin.close()

    with live_server.connect(database=db, user=user, password=password) as conn:
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{password}'")
        with pytest.raises(psycopg.Error) as exc:
            conn.execute("SELECT mdp_dml_wal_reset('RESET')")
        assert exc.value.sqlstate == "42501"


def test_dml_wal_reset_accepts_new_work(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE TABLE public.reset_target AS SELECT 1 AS id")
        conn.execute("INSERT INTO public.reset_target VALUES (2) WAIT 10")
        result = conn.execute(
            "SELECT * FROM mdp_dml_wal_reset('RESET')"
        ).fetchone()
        assert result[0] == "reset"
        after = conn.execute(
            "INSERT INTO public.reset_target VALUES (3) WAIT 10"
        ).fetchone()
        assert after[0] == "succeeded"
        assert conn.execute(
            "SELECT id FROM public.reset_target ORDER BY id"
        ).fetchall() == [(1,), (2,), (3,)]


def test_parameterized_insert_is_bound_before_queue(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE TABLE public.calendar (dt text, v bigint)")
        result = conn.execute(
            "INSERT INTO public.calendar (dt, v) VALUES (%s, %s)",
            ("2023-12-31 +03", 96),
            prepare=True,
        ).fetchone()
        assert result[0] == "queued"
        assert conn.execute(
            "SELECT dt, v FROM public.calendar"
        ).fetchall() == [("2023-12-31 +03", 96)]


def test_parameterized_dml_wait_is_bound_and_completed(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.param_wait (id BIGINT, v TEXT)"
        )
        inserted = conn.execute(
            "INSERT INTO public.param_wait (id, v) "
            "VALUES (%s, %s) WAIT 10",
            (1, "one"),
            prepare=True,
        ).fetchone()
        assert inserted[0] == "succeeded"
        assert inserted[4] == 1

        updated = conn.execute(
            "UPDATE public.param_wait SET v = %s "
            "WHERE id = %s WAIT 10",
            ("ONE", 1),
        ).fetchone()
        assert updated[0] == "succeeded"
        assert updated[4] == 1
        assert conn.execute(
            "SELECT id, v FROM public.param_wait"
        ).fetchall() == [(1, "ONE")]

        deleted = conn.execute(
            "DELETE FROM public.param_wait WHERE id = %s WAIT 10",
            (1,),
        ).fetchone()
        assert deleted[0] == "succeeded"
        assert deleted[4] == 1
        assert conn.execute(
            "SELECT count(*) FROM public.param_wait"
        ).fetchone()[0] == 0


def test_dbeaver_create_table_and_non_superuser_dml(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    user = "ddl_user_" + uuid.uuid4().hex[:6]
    password = "Testpass2!"
    admin.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
    admin.close()

    with live_server.connect(database=db) as db_admin:
        db_admin.execute(f"GRANT CREATE ON SCHEMA public TO {user}")

    with live_server.connect(database=db, user=user, password=password) as conn:
        conn.execute(f"ALTER USER current_user WITH PASSWORD '{password}'")
        conn.execute(
            """CREATE TABLE public.candle (
                "time" time NULL,
                "open" double precision NULL,
                "close" double precision NULL,
                low double precision NULL,
                high double precision NULL,
                volume bigint NULL
            )"""
        )
        result = conn.execute(
            "INSERT INTO public.candle "
            "VALUES ('12:00:00', 1.0, 2.0, 0.5, 2.5, 100) WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert conn.execute(
            "SELECT volume FROM public.candle"
        ).fetchall() == [(100,)]


def test_temporary_dml_stays_native(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE TEMP TABLE native_dml AS SELECT 1 AS id")
        conn.execute("INSERT INTO native_dml VALUES (2)")
        conn.execute("UPDATE native_dml SET id = 3 WHERE id = 2")
        conn.execute("DELETE FROM native_dml WHERE id = 1")
        assert conn.execute("SELECT id FROM native_dml").fetchall() == [(3,)]
        # Temp DML is native DuckDB, not the permanent queue contract.
        conn.execute("CREATE TEMP TABLE native_conflict (id INT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO native_conflict VALUES (1, 'a')")
        conn.execute(
            "INSERT INTO native_conflict VALUES (1, 'b') "
            "ON CONFLICT (id) DO UPDATE SET v = 'b'"
        )
        assert conn.execute(
            "SELECT id, v FROM native_conflict"
        ).fetchall() == [(1, "b")]
        returned = conn.execute(
            "INSERT INTO native_conflict VALUES (2, 'c') RETURNING id, v"
        ).fetchall()
        assert returned == [(2, "c")]


def test_unsupported_dml_surface_is_rejected(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute("CREATE TABLE public.surface AS SELECT 1 AS id")
        for sql in (
            "INSERT INTO public.surface VALUES (2) RETURNING id",
            "INSERT INTO public.surface VALUES (2) "
            "ON CONFLICT (id) DO NOTHING",
        ):
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(sql)
            assert exc.value.sqlstate == "0A000"


def test_cancel_running_dml_insert(live_server):
    admin = live_server.connect_admin()
    db = _db(admin)
    admin.close()

    with live_server.connect(database=db) as conn:
        conn.execute(
            "CREATE TABLE public.cancel_target (id BIGINT)"
        )
        queued = conn.execute(
            "INSERT INTO public.cancel_target "
            "SELECT i FROM range(1000000000) t(i)"
        ).fetchone()
        operation_id = queued[1]
        assert queued[0] in ("queued", "running")

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status = conn.execute(
                "SELECT status FROM mdp.dml_queue "
                f"WHERE operation_id = '{operation_id}'"
            ).fetchone()
            if status and status[0] == "running":
                break
            time.sleep(0.05)
        else:
            raise AssertionError("INSERT did not reach running state")

        cancelled = conn.execute(
            f"SELECT * FROM mdp_cancel_dml('{operation_id}')"
        ).fetchone()
        assert cancelled[0] == operation_id
        assert cancelled[1] is True
        status, rows, error, code = _wait(conn, operation_id, timeout=20)
        assert status == "cancelled"
        assert code == "57014"
        assert error == "canceled by user"
        assert conn.execute(
            "SELECT count(*) FROM public.cancel_target"
        ).fetchone()[0] == 0

        # The worker and queue remain usable after a cancellation.
        result = conn.execute(
            "INSERT INTO public.cancel_target VALUES (1) WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert conn.execute(
            "SELECT id FROM public.cancel_target"
        ).fetchall() == [(1,)]
