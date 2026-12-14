"""Flight node API tests for AI/planner integration."""

from __future__ import annotations

import os
import uuid

import pyarrow as pa
import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import ADMIN_PASSWORD, LiveServer
from mdtpdb.protocols.flight_client import MdtpFlightClient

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
    name = "ai_" + uuid.uuid4().hex[:10]
    admin.execute(f"CREATE DATABASE {name}")
    admin.close()
    return name


def _flight(server, database):
    client = MdtpFlightClient(server.flight_uri)
    client.login(
        user="admin",
        password=ADMIN_PASSWORD,
        database=database,
        schema="public",
    )
    return client


def test_materialize_and_catalog_actions(live_server):
    database = _database(live_server)
    client = _flight(live_server, database)
    try:
        result = client.materialize(
            "SELECT 1 AS x, 'a' AS y",
            "mat",
            database=database,
            schema="public",
        )
        assert result["rows"] == 1
        assert result["bytes"] > 0
        assert result["files"]

        # CTAS through Flight SQL also materializes server-side.
        assert client.query(
            "CREATE TABLE via_sql AS SELECT * FROM public.mat"
        ).num_rows == 0
        assert client.query(
            "SELECT * FROM via_sql"
        ).to_pydict() == {"x": [1], "y": ["a"]}

        tables = client.list_tables(database=database)
        names = {item["table"] for item in tables["tables"]}
        assert {"mat", "via_sql"} <= names

        parts = client.table_parts(
            database=database, schema="public", table="mat"
        )
        assert parts["count"] == 1
        part = parts["parts"][0]
        assert part["rows"] == 1
        assert part["row_groups"] >= 1
        assert part["columns"]["x"]["min"] == 1

        stats = client.table_stats(
            database, "public", "mat", sample_rows=100
        )
        assert stats["rows"] == 1
        assert stats["full"] is True
        assert stats["columns"]
    finally:
        client.logout()


def test_streaming_put_and_fragment_facts(live_server):
    database = _database(live_server)
    client = _flight(live_server, database)
    try:
        table = pa.table(
            {
                "x": pa.array(range(100_000)),
                "y": pa.array([f"v{i % 10}" for i in range(100_000)]),
            }
        )
        result = client.put(
            table, "streamed", database=database, schema="public"
        )
        assert result["rows"] == 100_000
        assert client.query(
            "SELECT count(*) AS n FROM streamed"
        ).to_pydict() == {"n": [100_000]}

        facts = client.execute_fragment("SELECT * FROM streamed")
        assert facts["done"] is True
        assert facts["rows"] == 100_000
        assert facts["bytes"] > 0
        assert facts["elapsed_seconds"] >= 0

        health = client.health()
        node = health["node"]
        assert "cpu_percent" in node
        assert "memory_available_bytes" in node
        assert "disk_free_bytes" in node
        assert node["sampled_at"]
    finally:
        client.logout()


def test_partition_and_register_actions(live_server):
    database = _database(live_server)
    admin = live_server.connect_admin()
    admin.autocommit = True
    with live_server.connect(database=database) as pg:
        pg.autocommit = True
        pg.execute(
            "CREATE TABLE events (ts TIMESTAMP, id BIGINT) "
            "PARTITION BY RANGE (ts)"
        )
    admin.close()

    client = _flight(live_server, database)
    try:
        added = client.add_partition(
            database,
            "public",
            "events",
            "p2026_01",
            lower="2026-01-01",
            upper="2026-02-01",
        )
        assert added["ok"] is True
        partitions = client.list_partitions(database, "public", "events")
        assert partitions["count"] == 1
        assert partitions["partitions"][0]["partition_name"] == "p2026_01"

        dropped = client.drop_partition(
            database, "public", "events", "p2026_01"
        )
        assert dropped["ok"] is True
        assert client.list_partitions(
            database, "public", "events"
        )["count"] == 0

        new_db = "ensured_" + uuid.uuid4().hex[:8]
        assert client.ensure_database(new_db)["ok"] is True
    finally:
        client.logout()


def test_server_side_copy_table(live_server):
    source_db = _database(live_server)
    target_db = _database(live_server)
    source = _flight(live_server, source_db)
    target = _flight(live_server, target_db)
    try:
        source.materialize(
            "SELECT 1 AS x, 'source' AS y",
            "items",
            database=source_db,
            schema="public",
        )
        result = target.copy_table(
            live_server.flight_uri,
            "items",
            "copied",
            source_database=source_db,
            source_schema="public",
            source_user="admin",
            source_password=ADMIN_PASSWORD,
            target_database=target_db,
            target_schema="public",
        )
        assert result["rows"] == 1
        assert target.query(
            "SELECT * FROM copied"
        ).to_pydict() == {"x": [1], "y": ["source"]}
    finally:
        target.logout()
        source.logout()
