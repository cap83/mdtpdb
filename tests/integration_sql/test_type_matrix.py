"""Live DuckDB → PostgreSQL type matrix.

The cases here are the executable source of truth for
`doc/type-compatibility.md`. They run against a real PG-wire server with the
patched riffq wheel; unsupported or lossy cases are asserted explicitly so a
future change cannot silently redefine them.

Run with:

    MDTPDB_TEST_RUN=1 MDTPDB_TEST_RIFFQ_TYPE_PATCH=1 \
        python -m pytest tests/integration_sql/test_type_matrix.py -q
"""

from __future__ import annotations

import datetime
import json
import os
import uuid
from decimal import Decimal

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MDTPDB_TEST_RIFFQ_TYPE_PATCH") != "1",
        reason="requires the patched riffq wheel for the type matrix",
    ),
]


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


def _query(server, expression: str):
    inner = f"SELECT {expression} AS v"
    outer = "SELECT mdp_query('" + inner.replace("'", "''") + "')"
    return server.connect().execute(outer)


def _oid_and_value(server, expression: str):
    cursor = _query(server, expression)
    row = cursor.fetchone()
    return cursor.description[0].type_code, row[0]


EXACT_CASES = [
    ("boolean", "true::BOOLEAN", 16, True),
    ("untyped_null", "NULL", 23, None),
    ("tinyint", "1::TINYINT", 21, 1),
    ("smallint", "1::SMALLINT", 21, 1),
    ("integer", "1::INTEGER", 23, 1),
    ("bigint", "1::BIGINT", 20, 1),
    ("hugeint", "1::HUGEINT", 1700, Decimal("1")),
    ("utinyint", "1::UTINYINT", 1_900_000_001, "1"),
    ("usmallint", "1::USMALLINT", 1_900_000_003, "1"),
    ("uinteger", "1::UINTEGER", 1_900_000_005, "1"),
    ("uhugeint", "340282366920938463463374607431768211455::UHUGEINT",
     1_900_000_011, "340282366920938463463374607431768211455"),
    ("bignum", "'123456789012345678901234567890'::BIGNUM",
     1_900_000_017, "123456789012345678901234567890"),
    ("time_ns", "TIME_NS '12:34:56.123456789'", 1_900_000_013,
     "12:34:56.123456789"),
    ("varchar", "'value'::VARCHAR", 25, "value"),
    ("blob", "'x'::BLOB", 17, b"x"),
    ("date", "DATE '2026-01-02'", 1082, datetime.date(2026, 1, 2)),
    ("time", "TIME '12:34:56.123456'", 1083, datetime.time(12, 34, 56, 123456)),
    ("timetz", "TIMETZ '12:34:56.123456+03'", 1266,
     datetime.time(12, 34, 56, 123456,
                   tzinfo=datetime.timezone(datetime.timedelta(hours=3)))),
    ("bit", "'1010'::BIT", 1562, "1010"),
    ("timestamp_s", "TIMESTAMP_S '2026-01-02 12:34:56'", 1114,
     datetime.datetime(2026, 1, 2, 12, 34, 56)),
    ("timestamp_ms", "TIMESTAMP_MS '2026-01-02 12:34:56.123'", 1114,
     datetime.datetime(2026, 1, 2, 12, 34, 56, 123000)),
    ("timestamp", "TIMESTAMP '2026-01-02 12:34:56.123456'", 1114,
     datetime.datetime(2026, 1, 2, 12, 34, 56, 123456)),
    ("timestamp_ns", "TIMESTAMP_NS '2026-01-02 12:34:56.123456789'",
     1_900_000_015, "2026-01-02 12:34:56.123456789"),
    ("timestamptz", "TIMESTAMPTZ '2026-01-02 12:34:56+03'", 1184,
     "2026-01-02T09:34:56+00:00"),
    ("interval", "CAST('1 day 02:03:04.123456' AS INTERVAL)", 1186,
     datetime.timedelta(days=1, seconds=7384, microseconds=123456)),
    ("ubigint", "18446744073709551615::UBIGINT", 1_900_000_007,
     "18446744073709551615"),
    ("uuid", "UUID '00000000-0000-0000-0000-000000000001'", 2950,
     "00000000-0000-0000-0000-000000000001"),
    ("enum", "CAST('happy' AS ENUM('happy', 'sad'))", 25, "happy"),
    ("geometry", "'POINT (0 0)'::GEOMETRY", 1_900_000_021, "POINT (0 0)"),
    ("variant", "'{\"a\": 1}'::VARIANT", 1_900_000_023, '{"a": 1}'),
    ("json", """'{"a": 1}'::JSON""", 114, '{"a": 1}'),
    ("struct", "CAST({'a': 1} AS STRUCT(a INTEGER))", 114, '{"a": 1}'),
    ("map", "MAP {'k': 1}", 114, '{"k": 1}'),
    ("list", "[1, 2, 3]::INTEGER[]", 1007, [1, 2, 3]),
]


@pytest.mark.parametrize(
    "name,expression,expected_oid,expected",
    EXACT_CASES,
    ids=[case[0] for case in EXACT_CASES],
)
def test_exact_type_matrix(live_server, name, expression, expected_oid, expected):
    admin = live_server.connect_admin()
    admin.close()

    oid, value = _oid_and_value(live_server, expression)

    assert oid == expected_oid, f"{name}: OID {oid}, expected {expected_oid}"
    if name == "timestamptz":
        assert value.isoformat() == expected
    elif name == "timetz":
        assert value == expected
        assert value.utcoffset() == datetime.timedelta(hours=3)
    elif name == "uuid":
        assert str(value) == expected
    elif name == "bit":
        assert str(value) == expected
    elif name in ("struct", "map", "json"):
        assert value == json.loads(expected)
    else:
        assert value == expected


def test_timestamptz_ns_type_and_nanoseconds(live_server):
    admin = live_server.connect_admin()
    admin.close()
    with live_server.connect() as conn:
        conn.execute("SELECT * FROM mdp_set_setting('TimeZone', 'UTC')")
        cursor = conn.execute(
            "SELECT mdp_query("
            "'SELECT ''2026-01-02 12:34:56.123456789+00''::TIMESTAMPTZ_NS AS v')"
        )
        assert cursor.description[0].type_code == 1_900_000_025
        assert cursor.fetchone()[0] == "2026-01-02 12:34:56.123456789+00"


def test_documented_lossy_cases(live_server):
    admin = live_server.connect_admin()
    admin.close()

    # No lossy cases remain in this helper; BIT and NULL-list elements are
    # covered by test_array_null and the EXACT_CASES matrix.


def test_json_oid_on_direct_query(live_server):
    admin = live_server.connect_admin()
    admin.close()

    with live_server.connect() as conn:
        cursor = conn.execute("SELECT \'{\"a\": 1}\'::JSON AS v")
        assert cursor.description[0].type_code == 114
        assert cursor.fetchone()[0] == {"a": 1}


def test_timetz_negative_offset(live_server):
    admin = live_server.connect_admin()
    admin.close()

    with live_server.connect() as conn:
        cursor = conn.execute("SELECT TIMETZ '12:34:56.123456-05:30' AS tz")
        assert cursor.description[0].type_code == 1266
        value = cursor.fetchone()[0]
        assert value.utcoffset() == -datetime.timedelta(hours=5, minutes=30)


def test_array_null_and_quoting(live_server):
    admin = live_server.connect_admin()
    admin.close()

    with live_server.connect() as conn:
        cursor = conn.execute("SELECT [1, NULL, 3]::INTEGER[] AS nums")
        assert cursor.description[0].type_code == 1007
        assert cursor.fetchone()[0] == [1, None, 3]

        cursor = conn.execute(
            "SELECT ['a,b', NULL, 'x\"y']::VARCHAR[] AS vals"
        )
        assert cursor.fetchone()[0] == ['a,b', None, 'x"y']


def test_managed_ctas_roundtrip(live_server):
    admin = live_server.connect_admin()
    admin.close()
    table = f"roundtrip_{uuid.uuid4().hex[:10]}"
    qualified = f"public.{table}"

    with live_server.connect() as conn:
        try:
            conn.execute(
                f"""
                CREATE TABLE {qualified} AS
                SELECT TIMETZ '12:34:56.123456+03' AS tz,
                       CAST('1 day 02:03:04.123456' AS INTERVAL) AS span,
                       '1010'::BIT AS bits,
                       UUID '00000000-0000-0000-0000-000000000001' AS id,
                       TIMESTAMP_NS '2026-01-02 12:34:56.123456789' AS ns,
                       [1, NULL, 3]::INTEGER[] AS nums
                """
            )
            cursor = conn.execute(f"SELECT * FROM {qualified}")
            assert [column.type_code for column in cursor.description] == [
                1266, 1186, 1562, 2950, 1_900_000_015, 1007
            ]
            row = cursor.fetchone()
            assert row[0].utcoffset() == datetime.timedelta(hours=3)
            assert row[1] == datetime.timedelta(
                days=1, seconds=7384, microseconds=123456
            )
            assert row[2] == "1010"
            assert str(row[3]) == "00000000-0000-0000-0000-000000000001"
            assert row[4] == "2026-01-02 12:34:56.123456789"
            assert row[5] == [1, None, 3]
        finally:
            try:
                conn.execute(f"DROP TABLE {qualified}")
            except Exception:
                pass


def test_ctas_replace_replaces_columns(live_server):
    admin = live_server.connect_admin()
    admin.close()
    table = f"replace_{uuid.uuid4().hex[:10]}"
    qualified = f"public.{table}"

    with live_server.connect() as conn:
        try:
            conn.execute(f"CREATE TABLE {qualified} AS SELECT 'x'::VARCHAR AS id")
            conn.execute(
                f"CREATE OR REPLACE TABLE {qualified} AS "
                "SELECT UUID '00000000-0000-0000-0000-000000000001' AS id"
            )
            cursor = conn.execute(f"SELECT id FROM {qualified}")
            assert cursor.description[0].type_code == 2950
            assert str(cursor.fetchone()[0]) == (
                "00000000-0000-0000-0000-000000000001"
            )
        finally:
            try:
                conn.execute(f"DROP TABLE {qualified}")
            except Exception:
                pass


def test_map_struct_json_oids_and_metadata(live_server):
    admin = live_server.connect_admin()
    table = f"complex_oids_{uuid.uuid4().hex[:10]}"
    qualified = f"public.{table}"
    try:
        admin.execute(
            f"CREATE TABLE {qualified} ("
            "m MAP(VARCHAR, INTEGER), "
            "s STRUCT(a INTEGER, b VARCHAR), "
            "ms MAP(VARCHAR, INTEGER)[], "
            "ss STRUCT(a INTEGER)[])"
        )
        admin.execute(
            f"INSERT INTO {qualified} VALUES ("
            "map(['a','b'], [1, NULL]), "
            "struct_pack(a := 2, b := 'x'), "
            "[map(['k'], [3]), NULL], "
            "[struct_pack(a := 4), NULL]"
            ") WAIT 10"
        )

        columns = admin.execute(
            "SELECT column_name, data_type, udt_name "
            "FROM information_schema.columns WHERE table_name = %s "
            "ORDER BY ordinal_position",
            (table,),
        ).fetchall()
        assert columns == [
            ("m", "json", "json"),
            ("s", "json", "json"),
            ("ms", "ARRAY", "_json"),
            ("ss", "ARRAY", "_json"),
        ]

        attributes = admin.execute(
            "SELECT attname, atttypid, format_type(atttypid, atttypmod) "
            "FROM pg_catalog.pg_attribute "
            "WHERE attrelid = (SELECT oid FROM pg_catalog.pg_class "
            "WHERE relname = %s) AND attnum > 0 ORDER BY attnum",
            (table,),
        ).fetchall()
        assert attributes == [
            ("m", 114, "json"),
            ("s", 114, "json"),
            ("ms", 199, "json[]"),
            ("ss", 199, "json[]"),
        ]

        cursor = admin.execute(f"SELECT m, s, ms, ss FROM {qualified}")
        assert [column.type_code for column in cursor.description] == [
            114, 114, 199, 199,
        ]
        assert cursor.fetchone() == (
            {"a": 1, "b": None},
            {"a": 2, "b": "x"},
            [{"k": 3}, None],
            [{"a": 4}, None],
        )

        ddl = admin.execute(
            f"SELECT mdp_get_ddl('main.public.{table}')"
        ).fetchone()[0]
        assert "MAP(VARCHAR, INTEGER)" in ddl
        assert "STRUCT(a INTEGER, b VARCHAR)" in ddl
    finally:
        try:
            admin.execute(f"DROP TABLE {qualified}")
        except Exception:
            pass
        admin.close()
