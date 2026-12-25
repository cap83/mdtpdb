# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""SQL USE <database> through PostgreSQL and Flight SQL."""

from __future__ import annotations

import os
import uuid

import pyarrow as pa
import pytest
from pyarrow import flight

psycopg = pytest.importorskip("psycopg")

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.protocols.flight_sql.protocol import pack_any
from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=3)
    try:
        server.start()
        yield server
    finally:
        server.close()


def _flight_sql_update(client, sql):
    writer, reader = client.client.do_put(
        flight.FlightDescriptor.for_command(
            pack_any(fs.CommandStatementUpdate(query=sql))
        ),
        pa.schema([]),
    )
    writer.done_writing()
    metadata = reader.read()
    writer.close()
    result = fs.DoPutUpdateResult()
    if metadata is not None:
        result.ParseFromString(metadata.to_pybytes())
    return result.record_count


def test_use_database_pg_and_flight(live_server):
    admin = live_server.connect_admin()
    database = f"use_db_{uuid.uuid4().hex[:8]}"
    admin.execute(f"CREATE DATABASE {database}")
    try:
        admin.execute(f"USE {database}")
        assert admin.execute("SELECT mdp_current_database()").fetchone()[0] == (
            database
        )
        admin.execute("CREATE TABLE public.use_items (id BIGINT)")
        assert admin.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = 'use_items'"
        ).fetchone() == ("use_items",)

        with pytest.raises(psycopg.Error, match="not found"):
            admin.execute("USE missing_use_database")
        with pytest.raises(psycopg.Error):
            admin.execute("USE")

        admin.execute("USE main")
        assert admin.execute("SELECT mdp_current_database()").fetchone()[0] == "main"
        assert admin.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = 'use_items'"
        ).fetchone() is None

        prepared_use = admin.execute(f"USE {database}", prepare=True)
        prepared_use.close()
        assert admin.execute("SELECT mdp_current_database()").fetchone()[0] == (
            database
        )
        admin.execute("USE main")

        client = MdtpFlightClient(live_server.flight_uri)
        try:
            client.login(
                user="admin",
                password=ADMIN_PASSWORD,
                database="main",
            )
            _flight_sql_update(client, f"USE {database}")
            assert client.query(
                "SELECT mdp_current_database() AS db"
            ).to_pydict() == {"db": [database]}
            assert client.query(
                "SELECT count(*) AS rows FROM public.use_items"
            ).to_pydict() == {"rows": [0]}
            _flight_sql_update(client, "USE main")
            assert client.query(
                "SELECT mdp_current_database() AS db"
            ).to_pydict() == {"db": ["main"]}

            # The legacy raw Flight query path also accepts USE.
            client.query(f"USE {database}")
            assert client.query(
                "SELECT mdp_current_database() AS db"
            ).to_pydict() == {"db": [database]}
            client.query("USE main")
        finally:
            try:
                client.logout()
            except Exception:
                pass
    finally:
        try:
            admin.execute("USE main")
        except Exception:
            pass
        admin.close()
        cleanup = live_server.connect_admin()
        try:
            cleanup.execute(f"DROP DATABASE {database}")
        finally:
            cleanup.close()
