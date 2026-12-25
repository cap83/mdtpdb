"""Extended DuckDB types through SQL DDL, Flight and PostgreSQL."""

from __future__ import annotations

import os
import uuid

import pyarrow as pa
import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import ADMIN_PASSWORD, LiveServer
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MDTPDB_TEST_RIFFQ_TYPE_PATCH") != "1",
        reason="requires the patched riffq wheel for extended type OIDs",
    ),
]

SYSTEM_OIDS = {
    "uint16": 1_900_000_011,
    "time_ns": 1_900_000_013,
    "timestamp_ns": 1_900_000_015,
    "bignum": 1_900_000_017,
    "union": 1_900_000_019,
    "geometry": 1_900_000_021,
    "variant": 1_900_000_023,
}


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        yield server
    finally:
        server.close()


def _table_name():
    return f"extended_{uuid.uuid4().hex[:8]}"


def test_extended_type_arrays_roundtrip_as_text_arrays(live_server):
    admin = live_server.connect_admin()
    table = _table_name()
    client = MdtpFlightClient(live_server.flight_uri)
    try:
        admin.execute(
            f"""CREATE TABLE public.{table} (
                id INTEGER,
                u UHUGEINT[],
                h HUGEINT[],
                b BIGNUM[],
                tn TIME_NS[],
                tz TIMETZ[],
                ts_s TIMESTAMP_S[],
                ts_ms TIMESTAMP_MS[],
                ts_ns TIMESTAMP_NS[],
                iv INTERVAL[],
                bits BIT[],
                un UNION(i INTEGER, v VARCHAR)[],
                g GEOMETRY[],
                var VARIANT[],
                nested UHUGEINT[][]
            )"""
        )
        names = [
            "id",
            "u",
            "h",
            "b",
            "tn",
            "tz",
            "ts_s",
            "ts_ms",
            "ts_ns",
            "iv",
            "bits",
            "un",
            "g",
            "var",
            "nested",
        ]
        values = [
            1,
            ["340282366920938463463374607431768211455"],
            ["170141183460469231731687303715884105727"],
            ["-123456789012345678901234567890"],
            ["12:34:56.123456789"],
            ["12:34:56.123456+03"],
            ["2026-01-02 12:34:56"],
            ["2026-01-02 12:34:56.123"],
            ["2026-01-02 12:34:56.123456789"],
            ["1 day 02:03:04.123456"],
            ["1010"],
            ['{"i":7}'],
            ["POINT (0 0)"],
            ['{"a":1}'],
            [["1", "2"]],
        ]
        schema = pa.schema(
            [
                ("id", pa.int32()),
                *[(name, pa.list_(pa.string())) for name in names[1:-1]],
                ("nested", pa.list_(pa.list_(pa.string()))),
            ]
        )
        data = pa.table(
            {name: [values[index]] for index, name in enumerate(names)},
            schema=schema,
        )
        client.login(user="admin", password=ADMIN_PASSWORD, database="main")
        client.put(data, table, mode="append")

        flight = client.query(
            f"SELECT * FROM public.{table} ORDER BY id"
        )
        row = flight.to_pylist()[0]
        assert row["u"] == ["340282366920938463463374607431768211455"]
        assert row["h"] == ["170141183460469231731687303715884105727"]
        assert row["b"] == ["-123456789012345678901234567890"]
        assert row["tn"] == ["12:34:56.123456789"]
        assert row["tz"] == ["12:34:56.123456+03"]
        assert row["ts_s"] == ["2026-01-02 12:34:56"]
        assert row["ts_ms"] == ["2026-01-02 12:34:56.123"]
        assert row["ts_ns"] == ["2026-01-02 12:34:56.123456789"]
        assert row["iv"] == ["1 day 02:03:04.123456"]
        assert row["bits"] == ["1010"]
        assert row["un"] == ['{"i":7}']
        assert row["g"] == ["POINT (0 0)"]
        assert row["var"] == ['{"a":1}']
        assert row["nested"] == [["1", "2"]]
        for field in flight.schema:
            if field.name in ("id", "nested"):
                continue
            assert pa.types.is_list(field.type)
            assert pa.types.is_string(field.type.value_type)

        cursor = admin.execute(
            f"SELECT * FROM public.{table} ORDER BY id"
        )
        assert [column.type_code for column in cursor.description] == [
            23,
            *([1009] * (len(names) - 1)),
        ]
        pg_row = cursor.fetchone()
        assert pg_row[1] == ["340282366920938463463374607431768211455"]
        assert pg_row[11] == ['{"i":7}']
        assert pg_row[12] == ["POINT (0 0)"]
        assert pg_row[13] == ['{"a":1}']
        assert pg_row[14] == [["1", "2"]]

        # SQL array functions still see the logical array element type.
        assert admin.execute(
            f"SELECT u[1], len(u) FROM public.{table}"
        ).fetchone() == ("340282366920938463463374607431768211455", 1)

        ddl = admin.execute(
            f"SELECT mdp_get_ddl('public.{table}')"
        ).fetchone()[0]
        assert "UHUGEINT[]" in ddl
        assert "UNION(i INTEGER, v VARCHAR)[]" in ddl
        assert "VARIANT[]" in ddl

        ctas = f"{table}_ctas"
        admin.execute(
            f"CREATE TABLE public.{ctas} AS SELECT * FROM public.{table}"
        )
        ctas_row = admin.execute(
            f"SELECT u, un, g, var, nested FROM public.{ctas}"
        ).fetchone()
        assert ctas_row == (
            ["340282366920938463463374607431768211455"],
            ['{"i":7}'],
            ["POINT (0 0)"],
            ['{"a":1}'],
            [["1", "2"]],
        )
        admin.execute(f"DROP TABLE public.{ctas}")
    finally:
        try:
            admin.execute(f"DROP TABLE IF EXISTS public.{table}")
        except Exception:
            pass
        try:
            client.logout()
        except Exception:
            pass
        admin.close()


def test_extended_types_ddl_flight_and_pg_roundtrip(live_server):
    admin = live_server.connect_admin()
    table = _table_name()
    client = MdtpFlightClient(live_server.flight_uri)
    try:
        admin.execute(
            f"""CREATE TABLE public.{table} (
                id INTEGER,
                h HUGEINT,
                uh UHUGEINT,
                b BIGNUM,
                vn VARINT,
                time_ns TIME_NS,
                ts_s TIMESTAMP_S,
                ts_ms TIMESTAMP_MS,
                ts_ns TIMESTAMP_NS,
                tz TIMETZ,
                iv INTERVAL,
                bit BIT,
                uni UNION(i INTEGER, v VARCHAR),
                g GEOMETRY,
                var VARIANT
            )"""
        )

        names = [
            "id",
            "h",
            "uh",
            "b",
            "vn",
            "time_ns",
            "ts_s",
            "ts_ms",
            "ts_ns",
            "tz",
            "iv",
            "bit",
            "uni",
            "g",
            "var",
        ]
        rows = [
            [
                1,
                "170141183460469231731687303715884105727",
                "340282366920938463463374607431768211455",
                "123456789012345678901234567890",
                "987654321098765432109876543210",
                "12:34:56.123456789",
                "2026-01-02 12:34:56",
                "2026-01-02 12:34:56.123",
                "2026-01-02 12:34:56.123456789",
                "12:34:56+03",
                "1 day 02:03:04.123456789",
                "1010",
                '{"i":7}',
                "POINT (0 0)",
                '{"a":1}',
            ],
            [
                2,
                "-1",
                "1",
                "-42",
                "42",
                "00:00:00.000000001",
                "2026-01-02 12:34:56",
                "2026-01-02 12:34:56.123",
                "2026-01-02 12:34:56.123456789",
                "12:34:56-05:30",
                "-1 day 02:03:04.123456789",
                "0",
                '{"v":"x"}',
                "POINT (1 2)",
                '{"b":[1,2]}',
            ],
        ]
        data = pa.table(
            {
                name: [str(row[index]) if index else row[index] for row in rows]
                for index, name in enumerate(names)
            },
            schema=pa.schema(
                [
                    (name, pa.int32() if name == "id" else pa.string())
                    for name in names
                ]
            ),
        )

        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        result = client.put(data, table, mode="append")
        assert result["rows"] == 2

        flight = client.query(f"SELECT * FROM public.{table} ORDER BY id")
        fields = {field.name: field for field in flight.schema}
        assert flight.num_rows == 2
        assert fields["h"].type == pa.decimal128(38, 0)
        assert pa.types.is_time64(fields["time_ns"].type)
        assert fields["time_ns"].type.unit == "ns"
        assert pa.types.is_timestamp(fields["ts_s"].type)
        assert fields["ts_s"].type.unit == "s"
        assert fields["ts_ms"].type.unit == "ms"
        assert fields["ts_ns"].type.unit == "ns"
        assert pa.types.is_interval(fields["iv"].type)
        assert pa.types.is_union(fields["uni"].type)
        assert fields["uh"].metadata[b"ARROW:extension:name"] == b"mdtpdb.uint16"
        assert fields["b"].metadata[b"ARROW:extension:name"] == b"mdtpdb.bignum"
        assert fields["tz"].metadata[b"ARROW:extension:name"] == b"mdtpdb.timetz"
        assert fields["bit"].metadata[b"ARROW:extension:name"] == b"mdtpdb.bit"
        assert fields["var"].metadata[b"ARROW:extension:name"] == b"mdtpdb.variant"
        assert fields["g"].metadata[b"ARROW:extension:name"] == b"geoarrow.wkb"
        # Do not use flight.to_pylist(): pyarrow refuses time64[ns] in a
        # pandas-less environment (as in the CI test image). Inspect only
        # the non-nanosecond columns through Arrow directly.
        assert flight.column("uh").to_pylist() == [
            "340282366920938463463374607431768211455",
            "1",
        ]
        assert flight.column("b").to_pylist() == [
            "123456789012345678901234567890",
            "-42",
        ]
        assert flight.column("uni").to_pylist() == [7, "x"]
        assert flight.column("var").to_pylist() == [
            '{"a":1}',
            '{"b":[1,2]}',
        ]

        cursor = admin.execute(
            "SELECT id, h, uh, b, vn, time_ns, ts_s, ts_ms, ts_ns, "
            "tz, iv, bit, uni, g, var "
            f"FROM public.{table} ORDER BY id"
        )
        assert [column.type_code for column in cursor.description] == [
            23,
            1700,
            SYSTEM_OIDS["uint16"],
            SYSTEM_OIDS["bignum"],
            SYSTEM_OIDS["bignum"],
            SYSTEM_OIDS["time_ns"],
            1114,
            1114,
            SYSTEM_OIDS["timestamp_ns"],
            1266,
            1186,
            1562,
            SYSTEM_OIDS["union"],
            SYSTEM_OIDS["geometry"],
            SYSTEM_OIDS["variant"],
        ]
        pg_rows = cursor.fetchall()
        assert str(pg_rows[0][2]) == "340282366920938463463374607431768211455"
        assert str(pg_rows[0][3]) == "123456789012345678901234567890"
        assert pg_rows[0][5] == "12:34:56.123456789"
        assert pg_rows[0][8] == "2026-01-02 12:34:56.123456789"
        assert pg_rows[0][12] == '{"i":7}'
        assert pg_rows[0][13] == "POINT (0 0)"
        assert pg_rows[0][14] == '{"a":1}'
        assert pg_rows[1][12] == '{"v":"x"}'

        info = admin.execute(
            "SELECT column_name, data_type, udt_name, udt_schema "
            "FROM information_schema.columns "
            f"WHERE table_schema = 'public' AND table_name = '{table}' "
            "AND column_name IN ('uh','b','time_ns','ts_ns','uni','g','var') "
            "ORDER BY column_name"
        ).fetchall()
        assert ("uh", "USER-DEFINED", "uint16", "mdp") in info
        assert ("b", "USER-DEFINED", "bignum", "mdp") in info
        assert ("time_ns", "USER-DEFINED", "time_ns", "mdp") in info
        assert ("ts_ns", "USER-DEFINED", "timestamp_ns", "mdp") in info
        assert ("uni", "USER-DEFINED", "union", "mdp") in info
        assert ("g", "USER-DEFINED", "geometry", "mdp") in info
        assert ("var", "USER-DEFINED", "variant", "mdp") in info

        types = admin.execute(
            "SELECT t.typname, t.oid, t.typtype, t.typcategory, t.typarray "
            "FROM pg_catalog.pg_type t "
            "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'mdp' AND t.typname IN "
            "('uint16','time_ns','timestamp_ns','bignum','union',"
            " 'geometry','variant')"
        ).fetchall()
        by_name = {
            name: (oid, typtype, category, array_oid)
            for name, oid, typtype, category, array_oid in types
        }
        for name, oid in SYSTEM_OIDS.items():
            assert by_name[name][:3] == (oid, "b", "U")
            assert by_name[name][3] > oid

        ddl = admin.execute(
            f"SELECT mdp_get_ddl('public.{table}')"
        ).fetchone()[0]
        assert "HUGEINT" in ddl
        assert "UHUGEINT" in ddl
        assert "BIGNUM" in ddl
        assert "TIME_NS" in ddl
        assert "UNION(i INTEGER, v VARCHAR)" in ddl
        assert "GEOMETRY" in ddl
        assert "VARIANT" in ddl

        # DDL aliases for custom mdp types must resolve without parser changes.
        alias_table = _table_name()
        admin.execute(
            f"""CREATE TABLE public.{alias_table} (
                a mdp.uint16, b mdp.bignum, v mdp.varint,
                t mdp.time_ns, n mdp.timestamp_ns,
                g mdp.geometry, x mdp.variant
            )"""
        )
        aliases = admin.execute(
            "SELECT column_name, udt_name, udt_schema "
            "FROM information_schema.columns "
            f"WHERE table_schema = 'public' AND table_name = '{alias_table}' "
            "ORDER BY ordinal_position"
        ).fetchall()
        assert aliases == [
            ("a", "uint16", "mdp"),
            ("b", "bignum", "mdp"),
            ("v", "bignum", "mdp"),
            ("t", "time_ns", "mdp"),
            ("n", "timestamp_ns", "mdp"),
            ("g", "geometry", "mdp"),
            ("x", "variant", "mdp"),
        ]
        admin.execute(f"DROP TABLE public.{alias_table}")
    finally:
        try:
            admin.execute(f"DROP TABLE IF EXISTS public.{table}")
        except Exception:
            pass
        try:
            client.logout()
        except Exception:
            pass
        admin.close()
