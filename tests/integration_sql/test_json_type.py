# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Managed JSON type across DDL, DML, CTAS, partitioning and Flight."""

from __future__ import annotations

import os
import uuid

import pyarrow as pa
import pytest
from pyarrow import flight

psycopg = pytest.importorskip("psycopg")

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.protocols.flight_sql.protocol import (
    PREPARED_CREATE,
    pack_any,
    unpack_any,
)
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


def _type(conn, table: str, column: str) -> str:
    return conn.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name = %s AND column_name = %s",
        (table, column),
    ).fetchone()[0]


def test_json_ddl_dml_and_ctas(live_server):
    admin = live_server.connect_admin()
    suffix = uuid.uuid4().hex[:8]
    table = f"json_type_{suffix}"
    ctas = f"json_ctas_{suffix}"
    try:
        admin.execute(f"CREATE TABLE public.{table} (id BIGINT, payload JSON)")
        assert _type(admin, table, "payload").lower() == "json"

        admin.execute(
            f'INSERT INTO public.{table} VALUES '
            '(1, \'{"name":"Alice","tags":["a","b"]}\'::JSON) WAIT 10'
        )
        with pytest.raises(psycopg.Error) as exc:
            admin.execute(
                f"INSERT INTO public.{table} VALUES (2, 'not json') WAIT 10"
            )
        assert "JSON" in str(exc.value) or "json" in str(exc.value)

        cursor = admin.execute(
            f"SELECT id, payload, payload->>'$.name' AS name "
            f"FROM public.{table} ORDER BY id"
        )
        description = {
            column.name: column.type_code for column in cursor.description
        }
        assert description["payload"] == 114
        assert cursor.fetchall() == [(1, {"name": "Alice", "tags": ["a", "b"]}, "Alice")]

        admin.execute(
            f"INSERT INTO public.{table} VALUES (2, NULL) WAIT 10"
        )
        cursor = admin.execute(
            f"SELECT payload FROM public.{table} WHERE id = 2"
        )
        assert cursor.description[0].type_code == 114
        assert cursor.fetchone()[0] is None
        admin.execute(
            f"DELETE FROM public.{table} WHERE id = 2 WAIT 10"
        )

        admin.execute(
            f'UPDATE public.{table} '
            'SET payload = \'{"name":"Alice 2"}\'::JSON '
            "WHERE id = 1 WAIT 10"
        )
        cursor = admin.execute(
            f"SELECT payload FROM public.{table} WHERE id = 1"
        )
        assert cursor.description[0].type_code == 114
        assert cursor.fetchone()[0] == {"name": "Alice 2"}

        admin.execute(
            f"DELETE FROM public.{table} WHERE id = 1 WAIT 10"
        )
        assert admin.execute(
            f"SELECT count(*) FROM public.{table}"
        ).fetchone()[0] == 0

        admin.execute(
            f"CREATE TABLE public.{ctas} AS SELECT "
            '\'{"a":1}\'::JSON AS payload, 1 AS id'
        )
        assert _type(admin, ctas, "payload").lower() == "json"
        cursor = admin.execute(
            f"SELECT payload FROM public.{ctas} WHERE id = 1"
        )
        assert cursor.description[0].type_code == 114
        assert cursor.fetchone()[0] == {"a": 1}
    finally:
        for name in (ctas, table):
            try:
                admin.execute(f"DROP TABLE public.{name}")
            except Exception:
                pass
        admin.close()


def test_json_partitioned_dml(live_server):
    admin = live_server.connect_admin()
    suffix = uuid.uuid4().hex[:8]
    table = f"json_part_{suffix}"
    try:
        admin.execute(
            f"CREATE TABLE public.{table} "
            "(event_date DATE, payload JSON) "
            "PARTITION BY RANGE (event_date)"
        )
        admin.execute(
            f"ALTER TABLE public.{table} ADD PARTITION p2026_01 "
            "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')"
        )
        admin.execute(
            f"INSERT INTO public.{table} VALUES "
            '(DATE \'2026-01-10\', \'{"a":1}\'::JSON) WAIT 10'
        )
        cursor = admin.execute(
            f"SELECT payload FROM public.{table} WHERE event_date = DATE '2026-01-10'"
        )
        assert cursor.description[0].type_code == 114
        assert cursor.fetchone()[0] == {"a": 1}
    finally:
        try:
            admin.execute(f"DROP TABLE public.{table}")
        except Exception:
            pass
        admin.close()


def test_json_flight_ingest_and_type_identity(live_server):
    admin = live_server.connect_admin()
    suffix = uuid.uuid4().hex[:8]
    existing = f"json_flight_{suffix}"
    new_table = f"json_flight_new_{suffix}"
    plain_table = f"json_flight_plain_{suffix}"
    try:
        admin.execute(
            f"CREATE TABLE public.{existing} (id BIGINT, payload JSON)"
        )
        client = MdtpFlightClient(live_server.flight_uri)
        try:
            client.login(
                user="admin",
                password="secret124",
                database="main",
            )
            client.put(
                pa.table(
                    {"id": [1], "payload": ['{"name":"A"}']}
                ),
                existing,
                database="main",
                schema="public",
                mode="append",
            )
            assert admin.execute(
                f"SELECT payload FROM public.{existing} WHERE id = 1"
            ).fetchone()[0] == {"name": "A"}

            with pytest.raises(Exception) as exc:
                client.put(
                    pa.table(
                        {"id": [2], "payload": ["not json"]}
                    ),
                    existing,
                    database="main",
                    schema="public",
                    mode="append",
                )
            assert "invalid JSON" in str(exc.value)
            assert admin.execute(
                f"SELECT count(*) FROM public.{existing}"
            ).fetchone()[0] == 1

            client.put(
                pa.table(
                    {"id": [3], "payload": ['{"name":"C"}']}
                ),
                existing,
                database="main",
                schema="public",
                mode="overwrite",
            )
            assert admin.execute(
                f"SELECT id, payload FROM public.{existing}"
            ).fetchall() == [(3, {"name": "C"})]

            client.put(
                pa.table(
                    {
                        "id": [1],
                        "payload": pa.array(
                            ['{"name":"B"}'], type=pa.json_()
                        ),
                    }
                ),
                new_table,
                database="main",
                schema="public",
                mode="append",
            )
            assert _type(admin, new_table, "payload").lower() == "json"
            assert admin.execute(
                f"SELECT payload FROM public.{new_table}"
            ).fetchone()[0] == {"name": "B"}

            # A plain Arrow string is not enough to invent a JSON column for a
            # new table; the Flight contract requires the arrow.json extension.
            client.put(
                pa.table(
                    {"id": [1], "payload": ['{"name":"C"}']}
                ),
                plain_table,
                database="main",
                schema="public",
                mode="append",
            )
            assert _type(admin, plain_table, "payload").lower() in (
                "character varying",
                "varchar",
            )

            # Flight SQL prepared INSERT must also advertise and bind the JSON
            # parameter column (as Arrow string) and preserve the target type.
            prepared = unpack_any(
                next(
                    client.client.do_action(
                        flight.Action(
                            PREPARED_CREATE,
                            pack_any(
                                fs.ActionCreatePreparedStatementRequest(
                                    query=(
                                        f"INSERT INTO public.{existing} "
                                        "(id, payload) VALUES (?, ?)"
                                    )
                                )
                            ),
                        )
                    )
                ).body.to_pybytes(),
                fs.ActionCreatePreparedStatementResult,
            )
            parameter_schema = pa.ipc.read_schema(
                pa.py_buffer(prepared.parameter_schema)
            )
            assert parameter_schema.names == ["0", "1"]
            assert parameter_schema.field("1").type == pa.string()
            writer, reader = client.client.do_put(
                flight.FlightDescriptor.for_command(
                    pack_any(
                        fs.CommandPreparedStatementUpdate(
                            prepared_statement_handle=prepared.prepared_statement_handle
                        )
                    )
                ),
                parameter_schema,
            )
            writer.write_table(
                pa.table(
                    {"0": [4], "1": ['{"name":"D"}']},
                    schema=parameter_schema,
                )
            )
            writer.done_writing()
            metadata = reader.read()
            writer.close()
            outcome = fs.DoPutUpdateResult()
            outcome.ParseFromString(metadata.to_pybytes())
            assert outcome.record_count == 1
            assert admin.execute(
                f"SELECT payload FROM public.{existing} WHERE id = 4"
            ).fetchone()[0] == {"name": "D"}
        finally:
            try:
                client.logout()
            except Exception:
                pass
    finally:
        for name in (existing, new_table, plain_table):
            try:
                admin.execute(f"DROP TABLE public.{name}")
            except Exception:
                pass
        admin.close()
