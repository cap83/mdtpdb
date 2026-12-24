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
