"""End-to-end coverage for the managed-parquet compression policy."""

from __future__ import annotations

import datetime
import os
import uuid
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

psycopg = pytest.importorskip("psycopg")

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient

from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


def _compressions(location: str) -> set[str]:
    return {
        pq.read_metadata(path).row_group(0).column(0).compression
        for path in Path(location).rglob("*.parquet")
    }


def test_compression_policy_applies_to_all_managed_writers():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=4, parquet_compression="zstd")
    try:
        server.start()
        admin = server.connect_admin()
        database = "compression_" + uuid.uuid4().hex[:8]
        admin.execute(f"CREATE DATABASE {database}")
        admin.close()

        client = MdtpFlightClient(server.flight_uri)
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
            client.put(
                pa.table({"id": pa.array(range(200_000), type=pa.int64())}),
                "large_events",
                database=database,
                schema="public",
                mode="append",
            )
        finally:
            client.logout()

        with server.connect(database=database) as conn:
            conn.autocommit = True
            conn.execute(
                "INSERT INTO public.events VALUES (4), (5) WAIT 10"
            )
            conn.execute(
                "UPDATE public.events SET id = id + 10 "
                "WHERE id = 1 WAIT 10"
            )
            conn.execute(
                "DELETE FROM public.events WHERE id = 5 WAIT 10"
            )
            conn.execute(
                "CREATE TABLE public.ctas_events AS "
                "SELECT * FROM public.events"
            )
            conn.execute(
                "CREATE TABLE public.part_events "
                "(event_date DATE, id BIGINT) "
                "PARTITION BY RANGE (event_date)"
            )
            conn.execute(
                "ALTER TABLE public.part_events ADD PARTITION p2026_01 "
                "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
            )
            conn.execute(
                "INSERT INTO public.part_events VALUES "
                "(DATE '2026-01-10', 1), (DATE '2026-01-11', 2) WAIT 10"
            )

        client = MdtpFlightClient(server.flight_uri)
        try:
            client.login(
                user="admin",
                password=ADMIN_PASSWORD,
                database=database,
            )
            client.put(
                pa.table(
                    {
                        "event_date": pa.array(
                            [datetime.date(2026, 1, 12)],
                            type=pa.date32(),
                        ),
                        "id": [3],
                    }
                ),
                "part_events",
                database=database,
                schema="public",
                mode="append",
            )
            result = client.compact(
                database=database,
                table="events",
                force=True,
            )
            assert result["compacted"] == 1
        finally:
            client.logout()

        with server.connect(database=database) as conn:
            locations = {}
            for table in (
                "events",
                "ctas_events",
                "part_events",
                "large_events",
            ):
                row = conn.execute(
                    "SELECT location FROM mdp.table_sizes "
                    f"WHERE table_name = '{table}'"
                ).fetchone()
                assert row is not None
                locations[table] = row[0]
            assert conn.execute(
                "SELECT count(*) FROM public.events"
            ).fetchone()[0] == 4
            assert conn.execute(
                "SELECT count(*) FROM public.ctas_events"
            ).fetchone()[0] == 4
            assert conn.execute(
                "SELECT count(*) FROM public.part_events"
            ).fetchone()[0] == 3
            assert conn.execute(
                "SELECT count(*) FROM public.large_events"
            ).fetchone()[0] == 200_000

        for table, location in locations.items():
            files = list(Path(location).rglob("*.parquet"))
            assert files, table
            assert _compressions(location) == {"ZSTD"}, table
    finally:
        server.close()
