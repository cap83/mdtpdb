"""End-to-end query log and mdp.query_log coverage."""

from __future__ import annotations

import os
import socket
import time
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import ADMIN_PASSWORD, LiveServer
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient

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


def _wait_rows(admin, sql: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = admin.execute(sql).fetchall()
        if rows:
            return rows
        time.sleep(0.1)
    raise AssertionError(f"query log row not found: {sql}")


def test_pg_and_flight_queries_are_logged_once(live_server):
    suffix = uuid.uuid4().hex[:8]
    pg_sql = f"SELECT 424242 AS qlog_pg_{suffix}"
    flight_sql = f"SELECT 777 AS qlog_flight_{suffix}"
    missing = f"SELECT * FROM qlog_missing_{suffix}"
    user = f"qlog_user_{suffix}"
    password = "QlogPass123!"

    with live_server.connect() as conn:
        conn.execute("SET client_encoding = 'UTF8'")
        conn.execute(pg_sql)
        with pytest.raises(Exception):
            conn.execute(missing)
        conn.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
        conn.execute(f"DROP USER {user}")

        rows = _wait_rows(
            conn,
            "SELECT host, protocol, client_ip, status, sqlstate, sql "
            "FROM mdp.query_log "
            f"WHERE sql = '{pg_sql}' OR sql = '{missing}' "
            f"OR sql LIKE 'CREATE USER {user}%' "
            f"OR sql LIKE 'DROP USER {user}%'",
        )
        by_sql = {row[5]: row for row in rows}
        assert by_sql[pg_sql] == (
            socket.gethostname(),
            "pg",
            "127.0.0.1",
            "ok",
            "",
            pg_sql,
        )
        assert by_sql[missing][:5] == (
            socket.gethostname(),
            "pg",
            "127.0.0.1",
            "error",
            "42P01",
        )
        password_row = next(
            row for row in rows if row[5].startswith(f"CREATE USER {user} ")
        )
        assert password not in password_row[5]
        assert "'***'" in password_row[5]

        # The PG statement is logged once by the PG gateway, not again by the
        # internal Flight session used to execute it.
        count = conn.execute(
            "SELECT count(*) FROM mdp.query_log "
            f"WHERE protocol = 'pg' AND sql = '{pg_sql}'"
        ).fetchone()[0]
        assert count == 1

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        reader = client.query_reader(flight_sql)
        assert reader.read_all().to_pydict() == {
            "qlog_flight_" + suffix: [777]
        }
    finally:
        try:
            client.logout()
        except Exception:
            pass

    with live_server.connect() as admin:
        rows = _wait_rows(
            admin,
            "SELECT host, protocol, client_ip, status, sql FROM mdp.query_log "
            f"WHERE sql = '{flight_sql}'",
        )
        assert rows == [
            (
                socket.gethostname(),
                "flight",
                "127.0.0.1",
                "ok",
                flight_sql,
            )
        ]


def test_query_profiles_capture_pg_and_flight_stages(live_server):
    suffix = uuid.uuid4().hex[:8]
    pg_sql = f"SELECT 424242 AS prof_pg_{suffix}, 'label' AS label"
    flight_sql = f"SELECT 777 AS prof_flight_{suffix}"

    with live_server.connect() as conn:
        conn.execute(pg_sql).fetchall()
        rows = _wait_rows(
            conn,
            "SELECT protocol, statement_class, status, rows_returned, sql, "
            "kind, profile_id, duration_ms "
            "FROM mdp.query_profiles "
            f"WHERE sql = '{pg_sql.replace(chr(39), chr(39) + chr(39))}'",
        )
        protocol, statement_class, status, rows_returned, sql, kind, profile_id, duration = rows[0]
        assert protocol == "pg"
        assert statement_class == "SELECT"
        assert status == "ok"
        assert rows_returned == 1
        assert sql == pg_sql
        assert kind == "select"
        assert duration >= 0

        resources = _wait_rows(
            conn,
            "SELECT cpu_ms, peak_memory_bytes, spill_bytes, plan_ms, "
            "execution_ms, read_bytes, write_bytes "
            "FROM mdp.query_profiles "
            f"WHERE profile_id = '{profile_id}'",
        )[0]
        assert resources[0] is not None
        assert resources[1] is not None
        assert resources[2] is not None
        assert resources[3] is not None
        assert resources[4] is not None
        assert resources[5] is not None
        assert resources[6] is not None

        plan_nodes = conn.execute(
            "SELECT count(*) FROM mdp.query_profile_plan_nodes "
            f"WHERE profile_id = '{profile_id}'"
        ).fetchone()[0]
        assert plan_nodes > 0

        stages = _wait_rows(
            conn,
            "SELECT stage, duration_ms FROM mdp.query_profile_stages "
            f"WHERE profile_id = '{profile_id}'",
        )
        names = {row[0] for row in stages}
        assert {"metadata", "setup", "execute", "result_return"} <= names
        assert all(row[1] >= 0 for row in stages)

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        reader = client.query_reader(flight_sql)
        reader.read_all()
    finally:
        try:
            client.logout()
        except Exception:
            pass

    with live_server.connect() as admin:
        rows = _wait_rows(
            admin,
            "SELECT protocol, statement_class, status, rows_returned "
            "FROM mdp.query_profiles "
            f"WHERE sql = '{flight_sql}'",
        )
        assert rows == [("flight", "SELECT", "ok", 1)]


def test_slow_queries_and_recent_errors_views(live_server):
    suffix = uuid.uuid4().hex[:8]
    missing = f"SELECT * FROM qlog_missing_{suffix}"
    with live_server.connect() as conn:
        conn.execute("SELECT 1").fetchall()
        with pytest.raises(Exception):
            conn.execute(missing)
        errors = _wait_rows(
            conn,
            "SELECT sql, status FROM mdp.recent_errors "
            f"WHERE sql = '{missing.replace(chr(39), chr(39) + chr(39))}'",
        )
        assert errors and errors[0][1] == "error"

        slow = _wait_rows(
            conn,
            "SELECT sql FROM mdp.slow_queries LIMIT 5",
        )
        assert slow


def test_ctas_and_dml_profiles_are_correlated(live_server):
    suffix = uuid.uuid4().hex[:8]
    table = f"prof_flow_{suffix}"
    with live_server.connect() as conn:
        conn.execute(
            f"CREATE TABLE public.{table} AS "
            "SELECT 1 AS id, 'a' AS label UNION ALL SELECT 2, 'b'"
        )
        ctas = _wait_rows(
            conn,
            "SELECT profile_id, statement_class, target, rows_returned, "
            "bytes_written, status "
            "FROM mdp.query_profiles "
            f"WHERE kind = 'ctas' AND target = 'public.{table}'",
        )
        profile_id, statement_class, target, rows, bytes_written, status = ctas[0]
        assert statement_class == "CTAS"
        assert target == f"public.{table}"
        assert rows == 2
        assert bytes_written > 0
        assert status == "ok"
        ctas_resources = conn.execute(
            "SELECT cpu_ms, peak_memory_bytes, plan_ms, execution_ms "
            "FROM mdp.query_profiles "
            f"WHERE profile_id = '{profile_id}'"
        ).fetchone()
        assert all(value is not None for value in ctas_resources)
        stages = {
            row[0]
            for row in conn.execute(
                "SELECT stage FROM mdp.query_profile_stages "
                f"WHERE profile_id = '{profile_id}'"
            ).fetchall()
        }
        assert {"metadata", "rewrite", "describe", "copy", "fsync"} <= stages

        inserted = conn.execute(
            f"INSERT INTO public.{table} SELECT 3, 'c' WAIT 60"
        ).fetchone()
        operation_id = inserted[1]
        dml = _wait_rows(
            conn,
            "SELECT profile_id, kind, statement_class, target, operation_id, "
            "rows_affected, status "
            "FROM mdp.query_profiles "
            f"WHERE kind = 'dml' AND operation_id = '{operation_id}'",
        )
        dml_id, kind, statement_class, target, operation_id, rows_affected, status = dml[0]
        assert kind == "dml"
        assert statement_class == "INSERT"
        assert target == f"public.{table}"
        assert rows_affected == 1
        assert status == "ok"
        dml_stages = {
            row[0]
            for row in conn.execute(
                "SELECT stage FROM mdp.query_profile_stages "
                f"WHERE profile_id = '{dml_id}'"
            ).fetchall()
        }
        assert {"queue_wait", "prepare", "worker", "commit"} <= dml_stages
        dml_resources = conn.execute(
            "SELECT cpu_ms, peak_memory_bytes, spill_bytes, read_bytes, "
            "write_bytes FROM mdp.query_profiles "
            f"WHERE profile_id = '{dml_id}'"
        ).fetchone()
        assert all(value is not None for value in dml_resources)
        dml_plan_nodes = conn.execute(
            "SELECT count(*) FROM mdp.query_profile_plan_nodes "
            f"WHERE profile_id = '{dml_id}'"
        ).fetchone()[0]
        assert dml_plan_nodes > 0

        updated = conn.execute(
            f"UPDATE public.{table} SET label = 'z' WHERE id = 1 WAIT 60"
        ).fetchone()
        update_id = updated[1]
        update_profile = _wait_rows(
            conn,
            "SELECT profile_id, rows_affected, statement_class "
            "FROM mdp.query_profiles "
            f"WHERE kind = 'dml' AND operation_id = '{update_id}'",
        )[0]
        assert update_profile[1] == 1
        assert update_profile[2] == "UPDATE"
        update_stages = {
            row[0]
            for row in conn.execute(
                "SELECT stage FROM mdp.query_profile_stages "
                f"WHERE profile_id = '{update_profile[0]}'"
            ).fetchall()
        }
        assert {"worker", "commit"} <= update_stages

        deleted = conn.execute(
            f"DELETE FROM public.{table} WHERE id = 2 WAIT 60"
        ).fetchone()
        delete_id = deleted[1]
        delete_profile = _wait_rows(
            conn,
            "SELECT profile_id, rows_affected, statement_class "
            "FROM mdp.query_profiles "
            f"WHERE kind = 'dml' AND operation_id = '{delete_id}'",
        )[0]
        assert delete_profile[1] == 1
        assert delete_profile[2] == "DELETE"
        conn.execute(f"DROP TABLE public.{table}")


def test_local_pg_profile_and_partition_selection_profiles(live_server):
    suffix = uuid.uuid4().hex[:8]
    table = f"prof_part_{suffix}"
    user = f"prof_user_{suffix}"
    password = "ProfPass123!"
    with live_server.connect() as conn:
        conn.execute(f"CREATE USER {user} WITH PASSWORD '{password}'")
        try:
            local = _wait_rows(
                conn,
                "SELECT profile_id, statement_class, protocol, kind "
                "FROM mdp.query_profiles "
                "WHERE kind = 'pg_local' "
                f"AND sql LIKE 'CREATE USER {user}%'",
            )[0]
            assert local[1] == "CREATE"
            assert local[2] == "pg"
            local_stages = conn.execute(
                "SELECT stage FROM mdp.query_profile_stages "
                f"WHERE profile_id = '{local[0]}'"
            ).fetchall()
            assert [row[0] for row in local_stages] == ["gateway"]
        finally:
            conn.execute(f"DROP USER {user}")

        conn.execute(
            f"CREATE TABLE public.{table} (d DATE, id BIGINT) "
            "PARTITION BY RANGE (d)"
        )
        conn.execute(
            f"ALTER TABLE public.{table} ADD PARTITION p1 "
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
        )
        conn.execute(
            f"INSERT INTO public.{table} VALUES "
            "(DATE '2026-01-10', 1)"
        )
        conn.execute(
            f"SELECT * FROM public.{table} "
            "WHERE d = DATE '2026-01-10'"
        ).fetchall()
        selected = _wait_rows(
            conn,
            "SELECT selected_partitions, selected_files "
            "FROM mdp.query_profiles "
            f"WHERE sql LIKE 'SELECT * FROM public.{table}%'",
        )[0]
        assert any(str(name).endswith(f"{table}/p1") for name in selected[0])
        assert selected[1]
        conn.execute(f"DROP TABLE public.{table}")
