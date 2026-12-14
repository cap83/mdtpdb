"""End-to-end catalog-managed range/list partitioning tests."""

from __future__ import annotations

import datetime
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
    name = "part_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    admin.close()
    return name


def test_partitioned_table_end_to_end(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        )
        conn.execute(
            "ALTER TABLE events ADD PARTITION p2026_01 "
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
        )
        conn.execute(
            "ALTER TABLE events ADD PARTITION p2026_02 "
            "FOR VALUES FROM ('2026-02-01') TO ('2026-03-01')"
        )
        conn.execute(
            "INSERT INTO events VALUES "
            "(DATE '2026-01-10', 1), (DATE '2026-02-10', 2) WAIT 5"
        )

        assert conn.execute(
            "SELECT * FROM events ORDER BY id"
        ).fetchall() == [
            (datetime.date(2026, 1, 10), 1),
            (datetime.date(2026, 2, 10), 2),
        ]
        assert conn.execute(
            "SELECT * FROM events WHERE event_date = DATE '2026-01-10'"
        ).fetchall() == [(datetime.date(2026, 1, 10), 1)]

        partitions = conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall()
        assert partitions == [("p2026_01", 1, 1), ("p2026_02", 1, 1)]

        with pytest.raises(Exception) as exc:
            conn.execute(
                "INSERT INTO events VALUES (DATE '2025-01-01', 3) WAIT 5"
            )
        assert "no partition" in str(exc.value)

        conn.execute(
            "ALTER TABLE events DROP PARTITION p2026_02"
        )
        assert conn.execute(
            "SELECT * FROM events"
        ).fetchall() == [(datetime.date(2026, 1, 10), 1)]


def test_list_partition_end_to_end(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE regions (region TEXT, id BIGINT) "
            "PARTITION BY LIST (region)"
        )
        conn.execute(
            "ALTER TABLE regions ADD PARTITION p_eu "
            "FOR VALUES IN ('eu', 'uk')"
        )
        conn.execute(
            "ALTER TABLE regions ADD PARTITION p_us "
            "FOR VALUES IN ('us')"
        )
        conn.execute(
            "INSERT INTO regions VALUES "
            "('eu', 1), ('uk', 2), ('us', 3) WAIT 5"
        )
        assert conn.execute(
            "SELECT * FROM regions ORDER BY id"
        ).fetchall() == [("eu", 1), ("uk", 2), ("us", 3)]
        assert conn.execute(
            "SELECT * FROM regions WHERE region = 'eu'"
        ).fetchall() == [("eu", 1)]
