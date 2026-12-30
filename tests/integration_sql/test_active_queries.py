"""Active-query diagnostics for suspended result streams."""

from __future__ import annotations

import os
import time

import pytest

psycopg = pytest.importorskip("psycopg")

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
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


def test_active_queries_marks_suspended_result_stream(live_server):
    admin = live_server.connect_admin()
    client = MdtpFlightClient(live_server.flight_uri)
    stream = None
    try:
        client.login(user="admin", password=ADMIN_PASSWORD)
        stream = client.query_reader(
            "SELECT i FROM range(1000000) AS t(i)"
        )
        first = stream.read_chunk()
        assert first.data.num_rows > 0
        session_id = client.session_id

        deadline = time.monotonic() + 10
        row = None
        while time.monotonic() < deadline:
            row = admin.execute(
                "SELECT waiting_for_client, waiting_for_client_seconds "
                "FROM mdp.active_queries "
                f"WHERE session_id = '{session_id}'"
            ).fetchone()
            if row and row[0]:
                break
            time.sleep(0.05)
        assert row is not None, "query did not appear in active_queries"
        assert row[0] is True
        assert row[1] >= 0
    finally:
        if stream is not None:
            stream.cancel()
        try:
            client.logout()
        except Exception:
            pass
        admin.close()
