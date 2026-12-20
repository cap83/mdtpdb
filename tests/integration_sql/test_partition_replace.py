# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Live SQL tests for buffer-backed partition attach/replace."""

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
    name = "partreplace_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    admin.close()
    return name


def test_replace_and_attach_partition_from_buffer(live_server):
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
            "INSERT INTO events VALUES (DATE '2026-01-10', 1) WAIT 5"
        )
        conn.execute(
            "CREATE TABLE events_buf (event_date DATE, id BIGINT)"
        )
        conn.execute(
            "INSERT INTO events_buf VALUES "
            "(DATE '2026-01-05', 10), (DATE '2026-01-06', 11) WAIT 5"
        )
        conn.execute(
            "ALTER TABLE events REPLACE PARTITION p2026_01 "
            "FROM TABLE events_buf"
        )
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(10,), (11,)]
        assert conn.execute(
            "SELECT count(*) FROM events_buf"
        ).fetchone()[0] == 2

        conn.execute(
            "CREATE TABLE events_buf_mar (event_date DATE, id BIGINT)"
        )
        conn.execute(
            "INSERT INTO events_buf_mar VALUES "
            "(DATE '2026-03-10', 30) WAIT 5"
        )
        conn.execute(
            "ALTER TABLE events ATTACH PARTITION p2026_03 "
            "FOR VALUES FROM ('2026-03-01') TO ('2026-04-01') "
            "FROM TABLE events_buf_mar"
        )
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(10,), (11,), (30,)]
        assert conn.execute(
            "SELECT partition_name, rows FROM mdp.table_partitions "
            "WHERE table_name = 'events' ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 2), ("p2026_03", 1)]


def test_exchange_partition_with_buffer(live_server):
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
            "INSERT INTO events VALUES (DATE '2026-01-10', 1) WAIT 5"
        )
        conn.execute(
            "CREATE TABLE events_buf (event_date DATE, id BIGINT)"
        )
        conn.execute(
            "INSERT INTO events_buf VALUES "
            "(DATE '2026-01-05', 10), (DATE '2026-01-06', 11) WAIT 5"
        )
        conn.execute(
            "ALTER TABLE events EXCHANGE PARTITION p2026_01 "
            "WITH TABLE events_buf"
        )
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(10,), (11,)]
        assert conn.execute(
            "SELECT id FROM events_buf ORDER BY id"
        ).fetchall() == [(1,)]
        conn.execute(
            "ALTER TABLE events EXCHANGE PARTITION p2026_01 "
            "WITH TABLE events_buf"
        )
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(1,)]
        assert conn.execute(
            "SELECT id FROM events_buf ORDER BY id"
        ).fetchall() == [(10,), (11,)]
