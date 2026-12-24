"""End-to-end ``ALTER TABLE ... REORDER BY`` tests."""

from __future__ import annotations

import datetime
import os
import time
import uuid
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest
from pyarrow import flight

psycopg = pytest.importorskip("psycopg")

from live_server import ADMIN_PASSWORD, LiveServer
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.protocols.flight_sql.protocol import pack_any
from mdtpdb.sql.text import quote_string_literal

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


def _table_folder(admin, table: str) -> Path:
    location = admin.execute(
        "SELECT location FROM mdp.table_sizes "
        f"WHERE table_name = '{table}'"
    ).fetchone()[0]
    return Path(location)


def _wait(admin, operation_id: str, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = admin.execute(
            "SELECT status, rows_affected, error, error_code "
            "FROM mdp.dml_queue "
            f"WHERE operation_id = '{operation_id}'"
        ).fetchone()
        if row is not None and row[0] in ("succeeded", "failed"):
            return row
        time.sleep(0.05)
    raise AssertionError(f"DML job {operation_id} did not finish")


def _create_shuffled_table(conn, table: str, rows: int = 250000) -> None:
    conn.execute(
        f"CREATE TABLE public.{table} AS "
        f"SELECT i::BIGINT AS id FROM range({rows}) t(i) "
        "ORDER BY (i * 7919) % 1000003"
    )


def _read_parquet_ids(
    folder: Path,
    pattern: str = "reorder-*.parquet",
    *,
    min_row_groups: int = 1,
) -> list[int]:
    files = sorted(folder.glob(pattern))
    assert len(files) == 1, files
    connection = duckdb.connect(":memory:")
    try:
        path = quote_string_literal(str(files[0]))
        rows = connection.execute(
            f"SELECT id FROM read_parquet({path})"
        ).fetchall()
        ranges = connection.execute(
            "SELECT stats_min, stats_max FROM parquet_metadata("
            f"{path}) WHERE path_in_schema = 'id' ORDER BY row_group_id"
        ).fetchall()
    finally:
        connection.close()
    assert len(ranges) >= min_row_groups
    parsed = [(int(low), int(high)) for low, high in ranges]
    for current, nxt in zip(parsed, parsed[1:]):
        assert current[0] > nxt[1], parsed
    return [int(row[0]) for row in rows]


def test_reorder_nonpartitioned_async_and_wait(live_server):
    table = "reorder_items_" + uuid.uuid4().hex[:8]
    with live_server.connect() as conn:
        conn.autocommit = True
        _create_shuffled_table(conn, table)
        before = conn.execute(
            f"SELECT id FROM public.{table} ORDER BY id"
        ).fetchall()
        result = conn.execute(
            f"ALTER TABLE public.{table} REORDER BY (id DESC)"
        ).fetchone()
        assert result[0] == "queued"
        assert result[1].startswith("dml_")
        assert result[2] == "reorder"
        operation_id = result[1]

    with live_server.connect() as admin:
        status, rows, error, code = _wait(admin, operation_id)
        assert (status, rows, error, code) == ("succeeded", 250000, None, None)
        folder = _table_folder(admin, table)
        assert _read_parquet_ids(folder, min_row_groups=2) == sorted(
            [row[0] for row in before], reverse=True
        )

    with live_server.connect() as conn:
        sync = conn.execute(
            f"ALTER TABLE public.{table} REORDER BY (id ASC) WAIT 30"
        ).fetchone()
        assert sync[0] == "succeeded"
        assert sync[4] == 250000
        assert conn.execute(
            f"SELECT id FROM public.{table} ORDER BY id"
        ).fetchall() == before


def test_reorder_partitioned(live_server):
    table = "reorder_events_" + uuid.uuid4().hex[:8]
    with live_server.connect() as conn:
        conn.autocommit = True
        conn.execute(
            f"CREATE TABLE public.{table} (event_date DATE, id BIGINT) "
            "PARTITION BY RANGE (event_date)"
        )
        conn.execute(
            f"ALTER TABLE public.{table} ADD PARTITION p1 "
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
        )
        conn.execute(
            f"ALTER TABLE public.{table} ADD PARTITION p2 "
            "FOR VALUES FROM ('2026-02-01') TO ('2026-03-01')"
        )
        conn.execute(
            f"INSERT INTO public.{table} VALUES "
            "(DATE '2026-01-10', 5), (DATE '2026-01-10', 1), "
            "(DATE '2026-01-10', 3), (DATE '2026-02-10', 8), "
            "(DATE '2026-02-10', 2), (DATE '2026-02-10', 7) WAIT 10"
        )
        result = conn.execute(
            f"ALTER TABLE public.{table} REORDER BY (id DESC) WAIT 30"
        ).fetchone()
        assert result[0] == "succeeded"
        assert result[4] == 6
        assert conn.execute(
            f"SELECT event_date, id FROM public.{table} "
            "ORDER BY event_date, id"
        ).fetchall() == [
            (datetime.date(2026, 1, 10), 1),
            (datetime.date(2026, 1, 10), 3),
            (datetime.date(2026, 1, 10), 5),
            (datetime.date(2026, 2, 10), 2),
            (datetime.date(2026, 2, 10), 7),
            (datetime.date(2026, 2, 10), 8),
        ]
        partitions = conn.execute(
            "SELECT partition_name, rows, file_count "
            "FROM mdp.table_partitions "
            f"WHERE table_name = '{table}' ORDER BY partition_name"
        ).fetchall()
        assert partitions == [("p1", 3, 1), ("p2", 3, 1)]

    with live_server.connect() as admin:
        folder = _table_folder(admin, table)
        assert _read_parquet_ids(folder / "partitions" / "p1") == [5, 3, 1]
        assert _read_parquet_ids(folder / "partitions" / "p2") == [8, 7, 2]


def test_reorder_flight_sql_update_is_async(live_server):
    table = "reorder_flight_" + uuid.uuid4().hex[:8]
    with live_server.connect() as conn:
        conn.autocommit = True
        _create_shuffled_table(conn, table, rows=1000)

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        writer, reader = client.client.do_put(
            flight.FlightDescriptor.for_command(
                pack_any(
                    fs.CommandStatementUpdate(
                        query=(
                            f"ALTER TABLE public.{table} "
                            "REORDER BY (id DESC)"
                        )
                    )
                )
            ),
            pa.schema([]),
        )
        writer.done_writing()
        metadata = reader.read()
        writer.close()
        result = fs.DoPutUpdateResult()
        if metadata is not None:
            result.ParseFromString(metadata.to_pybytes())
        # REORDER returns after enqueue so Flight SQL Update does not block.
        assert result.record_count == 0
    finally:
        try:
            client.logout()
        except Exception:
            pass

    with live_server.connect() as admin:
        row = admin.execute(
            "SELECT operation_id, kind, status FROM mdp.dml_queue "
            f"WHERE table_name = '{table}' AND kind = 'reorder' "
            "ORDER BY enqueued_at DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        operation_id, kind, _ = row
        assert kind == "reorder"
        assert _wait(admin, operation_id)[0] == "succeeded"
