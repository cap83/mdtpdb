"""End-to-end catalog-managed range/list partitioning tests."""

from __future__ import annotations

import datetime
import json
import os
import uuid

import pyarrow as pa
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

def test_partitioned_update_and_delete(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE events (event_date DATE, id BIGINT, payload TEXT) "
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
            "(DATE '2026-01-10', 1, 'a'), "
            "(DATE '2026-01-10', 2, 'b'), "
            "(DATE '2026-02-10', 3, 'c') WAIT 5"
        )

        conn.execute(
            "UPDATE events SET payload = payload || '-x', id = id + 10 "
            "WHERE event_date = DATE '2026-01-10' WAIT 5"
        )
        assert conn.execute(
            "SELECT id, payload FROM events ORDER BY id"
        ).fetchall() == [(3, 'c'), (11, 'a-x'), (12, 'b-x')]
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 2, 1), ("p2026_02", 1, 1)]

        with pytest.raises(Exception) as exc:
            conn.execute(
                "UPDATE events SET event_date = DATE '2026-02-01' "
                "WHERE id = 11 WAIT 5"
            )
        assert "partition key" in str(exc.value)

        conn.execute("DELETE FROM events WHERE id = 11 WAIT 5")
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(3,), (12,)]

        conn.execute(
            "DELETE FROM events WHERE event_date = DATE '2026-01-10' WAIT 5"
        )
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(3,)]
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 0, 0), ("p2026_02", 1, 1)]

        # An emptied partition can be loaded again.
        conn.execute(
            "INSERT INTO events VALUES (DATE '2026-01-11', 7, 'new') WAIT 5"
        )
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(3,), (7,)]


def test_list_partition_update_and_delete(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE regions (region TEXT, id BIGINT) "
            "PARTITION BY LIST (region)"
        )
        conn.execute(
            "ALTER TABLE regions ADD PARTITION p_eu FOR VALUES IN ('eu', 'uk')"
        )
        conn.execute(
            "ALTER TABLE regions ADD PARTITION p_us FOR VALUES IN ('us')"
        )
        conn.execute(
            "INSERT INTO regions VALUES ('eu', 1), ('uk', 2), ('us', 3) WAIT 5"
        )
        conn.execute(
            "UPDATE regions SET id = id + 100 WHERE region = 'eu' WAIT 5"
        )
        assert conn.execute(
            "SELECT region, id FROM regions ORDER BY id"
        ).fetchall() == [("uk", 2), ("us", 3), ("eu", 101)]
        conn.execute("DELETE FROM regions WHERE id = 3 WAIT 5")
        assert conn.execute(
            "SELECT region, id FROM regions ORDER BY id"
        ).fetchall() == [("uk", 2), ("eu", 101)]


def test_partitioned_dml_all_partitions(live_server):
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
            "(DATE '2026-01-10', 1), "
            "(DATE '2026-01-10', 2), "
            "(DATE '2026-02-10', 3) WAIT 5"
        )
        conn.execute("UPDATE events SET id = id + 100 WAIT 5")
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(101,), (102,), (103,)]
        conn.execute("DELETE FROM events WHERE id >= 0 WAIT 5")
        assert conn.execute("SELECT id FROM events").fetchall() == []
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 0, 0), ("p2026_02", 0, 0)]

def test_partitioned_compaction_via_flight(live_server):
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
        conn.execute(
            "INSERT INTO events VALUES "
            "(DATE '2026-01-11', 3), (DATE '2026-02-11', 4) WAIT 5"
        )
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 2, 2), ("p2026_02", 2, 2)]

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(user="admin", password=ADMIN_PASSWORD)
        result = client.compact(database=database, table="events")
        assert result["compacted"] == 1
    finally:
        client.logout()

    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 2, 1), ("p2026_02", 2, 1)]
        assert conn.execute(
            "SELECT count(*) FROM events"
        ).fetchone()[0] == 4

def test_nonpartitioned_compaction_via_flight(live_server):
    database = _database(live_server)
    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database=database,
        )
        client.put(
            pa.table({"id": [1, 2]}),
            "events",
            database=database,
            schema="public",
            mode="append",
        )
        client.put(
            pa.table({"id": [3]}),
            "events",
            database=database,
            schema="public",
            mode="append",
        )
        result = client.compact(database=database, table="events")
        assert result["compacted"] == 1
    finally:
        client.logout()

    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        assert conn.execute(
            "SELECT count(*) FROM mdp.compaction_files "
            "WHERE table_name = 'events' AND state = 'manifest'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT id FROM public.events ORDER BY id"
        ).fetchall() == [(1,), (2,), (3,)]


def test_explain_shows_selected_partitions(live_server):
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
        default_plan = conn.execute(
            "EXPLAIN SELECT * FROM events "
            "WHERE event_date = DATE '2026-01-10'"
        ).fetchall()
        default_text = "\n".join(row[0] for row in default_plan)
        assert "Partition pruning:" in default_text
        assert "p2026_01" in default_text
        assert "p2026_02" not in default_text

        conn.execute("SET is_duckdb_explain = true")
        rows = conn.execute(
            "EXPLAIN SELECT * FROM events "
            "WHERE event_date = DATE '2026-01-10'"
        ).fetchall()
        diagnostic = [
            json.loads(row[1])
            for row in rows
            if row[0] == "partition_pruning"
        ]
        assert diagnostic
        event = next(
            item for item in diagnostic[0] if item["table"] == "events"
        )
        assert event["partitions"] == ["p2026_01"]
        assert len(event["files"]) == 1

        none_rows = conn.execute(
            "EXPLAIN SELECT * FROM events "
            "WHERE event_date = DATE '2030-01-01'"
        ).fetchall()
        none_diagnostic = [
            json.loads(row[1])
            for row in none_rows
            if row[0] == "partition_pruning"
        ]
        event = next(
            item for item in none_diagnostic[0] if item["table"] == "events"
        )
        assert event["partitions"] == []
        assert event["files"] == []

def test_partitioned_flight_ingest_runs_through_worker(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        )
        conn.execute(
            "ALTER TABLE events SET PARTITION INTERVAL '1 month'"
        )

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database=database,
        )
        result = client.put(
            pa.table(
                {
                    "event_date": [
                        datetime.date(2026, 1, 10),
                        datetime.date(2026, 2, 10),
                    ],
                    "id": [1, 2],
                }
            ),
            "events",
            database=database,
            schema="public",
            mode="append",
        )
        assert result["rows"] == 2
    finally:
        client.logout()

    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [("p2026_01", 1, 1), ("p2026_02", 1, 1)]
        assert conn.execute(
            "SELECT id FROM public.events ORDER BY id"
        ).fetchall() == [(1,), (2,)]


def test_partitioned_insert_auto_creates_range_partitions(live_server):
    database = _database(live_server)
    with live_server.connect(database=database) as conn:
        conn.autocommit = True
        conn.execute(
            "CREATE TABLE events (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        )
        conn.execute(
            "ALTER TABLE events SET PARTITION INTERVAL '1 month'"
        )
        conn.execute(
            "INSERT INTO events VALUES "
            "(DATE '2026-01-10', 1), "
            "(DATE '2026-03-10', 2) WAIT 5"
        )
        assert conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions WHERE table_name = 'events' "
            "ORDER BY partition_name"
        ).fetchall() == [
            ("p2026_01", 1, 1),
            ("p2026_03", 1, 1),
        ]
        assert conn.execute(
            "SELECT id FROM events ORDER BY id"
        ).fetchall() == [(1,), (2,)]
