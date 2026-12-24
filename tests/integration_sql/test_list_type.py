# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Managed LIST columns use native PostgreSQL array OIDs."""

from __future__ import annotations

import datetime
import os
import uuid
from decimal import Decimal

import pyarrow as pa
import pytest

psycopg = pytest.importorskip("psycopg")

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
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


def test_list_ddl_dml_and_native_array_oids(live_server):
    admin = live_server.connect_admin()
    name = f"list_types_{uuid.uuid4().hex[:8]}"
    ctas = f"list_ctas_{uuid.uuid4().hex[:8]}"
    qualified = f"public.{name}"
    try:
        admin.execute(
            f"CREATE TABLE {qualified} ("
            "id BIGINT, "
            "bools BOOLEAN[], "
            "smalls SMALLINT[], "
            "ints INTEGER[], "
            "bigs BIGINT[], "
            "floats FLOAT[], "
            "doubles DOUBLE[], "
            "nums DECIMAL(10,2)[], "
            "texts VARCHAR[], "
            "blobs BLOB[], "
            "dates DATE[], "
            "times TIME[], "
            "timestamps TIMESTAMP[], "
            "timestamptzs TIMESTAMPTZ[]"
            ")"
        )
        admin.execute(
            f"INSERT INTO {qualified} VALUES ("
            "1, "
            "[true, false], "
            "[1, 2], "
            "[1, 2], "
            "[1, 2], "
            "[1.5, 2.5], "
            "[1.5, 2.5], "
            "[1.25, 2.50], "
            "['a', NULL, 'b'], "
            "['x'::BLOB, NULL], "
            "[DATE '2026-01-01'], "
            "[TIME '12:00:00'], "
            "[TIMESTAMP '2026-01-01 12:00:00'], "
            "[TIMESTAMPTZ '2026-01-01 12:00:00+03']"
            ") WAIT 10"
        )

        cursor = admin.execute(
            f"SELECT bools, smalls, ints, bigs, floats, doubles, nums, "
            f"texts, blobs, dates, times, timestamps, timestamptzs "
            f"FROM {qualified} WHERE id = 1"
        )
        assert [column.type_code for column in cursor.description] == [
            1000,
            1005,
            1007,
            1016,
            1021,
            1022,
            1231,
            1009,
            1001,
            1182,
            1183,
            1115,
            1185,
        ]
        row = cursor.fetchone()
        assert row[0] == [True, False]
        assert row[1] == [1, 2]
        assert row[2] == [1, 2]
        assert row[3] == [1, 2]
        assert row[4] == [1.5, 2.5]
        assert row[5] == [1.5, 2.5]
        assert row[6] == [Decimal("1.25"), Decimal("2.50")]
        assert row[7] == ["a", None, "b"]
        assert [None if item is None else bytes(item) for item in row[8]] == [
            b"x",
            None,
        ]
        assert row[9] == [datetime.date(2026, 1, 1)]
        assert row[10] == [datetime.time(12, 0)]
        assert row[11] == [datetime.datetime(2026, 1, 1, 12, 0)]
        assert row[12][0].astimezone(datetime.timezone.utc) == (
            datetime.datetime(2026, 1, 1, 9, 0, tzinfo=datetime.timezone.utc)
        )

        columns = admin.execute(
            "SELECT column_name, data_type, udt_name "
            "FROM information_schema.columns "
            "WHERE table_name = %s ORDER BY ordinal_position",
            (name,),
        ).fetchall()
        by_name = {column: (data_type, udt_name) for column, data_type, udt_name in columns}
        assert by_name["ints"] == ("ARRAY", "_int4")
        assert by_name["texts"] == ("ARRAY", "_text")
        assert by_name["bools"] == ("ARRAY", "_bool")
        assert by_name["dates"] == ("ARRAY", "_date")
        assert by_name["timestamps"] == ("ARRAY", "_timestamp")
        assert by_name["timestamptzs"] == ("ARRAY", "_timestamptz")

        admin.execute(
            f"CREATE TABLE public.{ctas} AS SELECT "
            "[true, false]::BOOLEAN[] AS bools, "
            "[1, 2]::INTEGER[] AS ints, "
            "['a', 'b']::VARCHAR[] AS texts, "
            "[DATE '2026-01-02']::DATE[] AS dates"
        )
        cursor = admin.execute(
            f"SELECT bools, ints, texts, dates FROM public.{ctas}"
        )
        assert [column.type_code for column in cursor.description] == [
            1000,
            1007,
            1009,
            1182,
        ]
    finally:
        for table in (ctas, name):
            try:
                admin.execute(f"DROP TABLE public.{table}")
            except Exception:
                pass
        admin.close()


def test_managed_uuid_json_and_nested_lists(live_server):
    admin = live_server.connect_admin()
    name = f"list_nested_{uuid.uuid4().hex[:8]}"
    qualified = f"public.{name}"
    try:
        admin.execute(
            f"CREATE TABLE {qualified} ("
            "u UUID[], "
            "j JSON[], "
            "ints INTEGER[][], "
            "tags VARCHAR[][]"
            ")"
        )
        columns = admin.execute(
            "SELECT column_name, data_type, udt_name "
            "FROM information_schema.columns "
            "WHERE table_name = %s ORDER BY ordinal_position",
            (name,),
        ).fetchall()
        assert columns == [
            ("u", "ARRAY", "_uuid"),
            ("j", "ARRAY", "_json"),
            ("ints", "ARRAY", "_int4"),
            ("tags", "ARRAY", "_text"),
        ]

        admin.execute(
            f"INSERT INTO {qualified} VALUES ("
            "[UUID '00000000-0000-0000-0000-000000000001', NULL], "
            "['{\"a\": 1}'::JSON, NULL], "
            "[[1, 2], [3, 4]], "
            "[['a,b', NULL], ['x\"y', 'z']]"
            ") WAIT 10"
        )
        cursor = admin.execute(
            f"SELECT u, j, ints, tags FROM {qualified}"
        )
        assert [column.type_code for column in cursor.description] == [
            2951,
            199,
            1007,
            1009,
        ]
        row = cursor.fetchone()
        assert row[0][0] == uuid.UUID(
            "00000000-0000-0000-0000-000000000001"
        )
        assert row[0][1] is None
        assert row[1][0] == {"a": 1}
        assert row[1][1] is None
        assert row[2] == [[1, 2], [3, 4]]
        assert row[3] == [["a,b", None], ['x"y', "z"]]

        admin.execute(
            f"UPDATE {qualified} SET "
            "u = [UUID '00000000-0000-0000-0000-000000000002'], "
            "j = ['{\"b\": 2}'::JSON], "
            "ints = [[5, 6]], "
            "tags = [['q']] WAIT 10"
        )
        cursor = admin.execute(
            f"SELECT u, j, ints, tags FROM {qualified}"
        )
        assert [column.type_code for column in cursor.description] == [
            2951,
            199,
            1007,
            1009,
        ]
        row = cursor.fetchone()
        assert row[0] == [
            uuid.UUID("00000000-0000-0000-0000-000000000002")
        ]
        assert row[1] == [{"b": 2}]
        assert row[2] == [[5, 6]]
        assert row[3] == [["q"]]

        admin.execute(f"DELETE FROM {qualified} WAIT 10")
        assert admin.execute(f"SELECT * FROM {qualified}").fetchall() == []
    finally:
        try:
            admin.execute(f"DROP TABLE {qualified}")
        except Exception:
            pass
        admin.close()


def test_nested_list_expression_oid_and_values(live_server):
    admin = live_server.connect_admin()
    try:
        cursor = admin.execute(
            "SELECT [[1, 2], [3, 4]]::INTEGER[][] AS ints, "
            "[['a,b', NULL], ['x\"y', 'z']]::VARCHAR[][] AS tags"
        )
        assert [column.type_code for column in cursor.description] == [
            1007,
            1009,
        ]
        assert cursor.fetchone() == (
            [[1, 2], [3, 4]],
            [["a,b", None], ['x"y', "z"]],
        )
    finally:
        admin.close()


def test_flight_ingest_validates_extension_lists(live_server):
    admin = live_server.connect_admin()
    table = f"list_ext_flight_{uuid.uuid4().hex[:8]}"
    try:
        admin.execute(
            f"CREATE TABLE public.{table} "
            "(u UUID[], j JSON[], m INTEGER[][])"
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
                    {
                        "u": pa.array(
                            [["00000000-0000-0000-0000-000000000001", None]],
                            type=pa.list_(pa.string()),
                        ),
                        "j": pa.array(
                            [['{"a": 1}', None]],
                            type=pa.list_(pa.string()),
                        ),
                        "m": pa.array(
                            [[[1, 2], [3, 4]]],
                            type=pa.list_(pa.list_(pa.int32())),
                        ),
                    }
                ),
                table,
                database="main",
                schema="public",
                mode="append",
            )
            cursor = admin.execute(
                f"SELECT u, j, m FROM public.{table}"
            )
            assert [column.type_code for column in cursor.description] == [
                2951,
                199,
                1007,
            ]
            assert cursor.fetchall() == [
                (
                    [uuid.UUID("00000000-0000-0000-0000-000000000001"), None],
                    [{"a": 1}, None],
                    [[1, 2], [3, 4]],
                )
            ]

            with pytest.raises(Exception, match="list column"):
                client.put(
                    pa.table(
                        {
                            "u": pa.array(
                                [["bad"]], type=pa.list_(pa.string())
                            ),
                            "j": pa.array(
                                [["not json"]], type=pa.list_(pa.string())
                            ),
                            "m": pa.array(
                                [[[1], [2, 3]]],
                                type=pa.list_(pa.list_(pa.int32())),
                            ),
                        }
                    ),
                    table,
                    database="main",
                    schema="public",
                    mode="append",
                )
            assert admin.execute(
                f"SELECT count(*) FROM public.{table}"
            ).fetchone()[0] == 1
        finally:
            try:
                client.logout()
            except Exception:
                pass
    finally:
        try:
            admin.execute(f"DROP TABLE public.{table}")
        except Exception:
            pass
        admin.close()


def test_list_flight_ingest_and_string_type_gate(live_server):
    admin = live_server.connect_admin()
    table = f"list_api_{uuid.uuid4().hex[:8]}"
    try:
        with pytest.raises(psycopg.Error) as exc:
            admin.execute("CREATE TABLE public.bad (v VARCHAR(10))")
        assert "unbounded VARCHAR" in str(exc.value)
        with pytest.raises(psycopg.Error) as exc:
            admin.execute("SELECT CAST(1 AS VARCHAR(5))")
        assert "unbounded VARCHAR" in str(exc.value)
        admin.execute(
            "CREATE TABLE public.str_ok (v VARCHAR, t TEXT, s STRING)"
        )
        assert [
            row[1]
            for row in admin.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'str_ok' ORDER BY ordinal_position"
            ).fetchall()
        ] == ["text", "text", "text"]

        # Direct expressions exercise UUID[]/JSON[] even where managed DDL
        # still has a separate type-preservation gap.
        cursor = admin.execute(
            "SELECT [UUID '00000000-0000-0000-0000-000000000001'] AS u, "
            "['{\"a\":1}'::JSON] AS j"
        )
        assert [column.type_code for column in cursor.description] == [
            2951,
            199,
        ]
        assert cursor.fetchall() == [
            (
                [uuid.UUID("00000000-0000-0000-0000-000000000001")],
                [{"a": 1}],
            )
        ]

        client = MdtpFlightClient(live_server.flight_uri)
        try:
            client.login(
                user="admin",
                password="secret124",
                database="main",
            )
            data = pa.table(
                {
                    "id": [1, 2],
                    "ints": pa.array(
                        [[1, 2], None],
                        type=pa.list_(pa.int32()),
                    ),
                    "texts": pa.array(
                        [["a", None, "b"], []],
                        type=pa.list_(pa.string()),
                    ),
                    "bools": pa.array(
                        [[True, False], None],
                        type=pa.list_(pa.bool_()),
                    ),
                }
            )
            client.put(
                data,
                table,
                database="main",
                schema="public",
                mode="append",
            )
            flight = client.query(
                f"SELECT ints, texts, bools FROM public.{table} ORDER BY id"
            )
            assert flight.schema.field("ints").type == pa.list_(pa.int32())
            assert flight.schema.field("texts").type == pa.list_(pa.string())
            assert flight.schema.field("bools").type == pa.list_(pa.bool_())
            assert flight.to_pydict() == {
                "ints": [[1, 2], None],
                "texts": [["a", None, "b"], []],
                "bools": [[True, False], None],
            }

            cursor = admin.execute(
                f"SELECT ints, texts, bools FROM public.{table} ORDER BY id"
            )
            assert [column.type_code for column in cursor.description] == [
                1007,
                1009,
                1000,
            ]
        finally:
            try:
                client.logout()
            except Exception:
                pass
    finally:
        for name in (table, "bad", "str_ok"):
            try:
                admin.execute(f"DROP TABLE public.{name}")
            except Exception:
                pass
        admin.close()
