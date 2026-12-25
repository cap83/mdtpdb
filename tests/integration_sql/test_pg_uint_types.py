"""pguint-compatible PostgreSQL unsigned types in the mdp system schema."""

from __future__ import annotations

import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import LiveServer

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("MDTPDB_TEST_RIFFQ_TYPE_PATCH") != "1",
        reason="requires the patched riffq wheel for pguint OIDs",
    ),
]

UINT_OIDS = {
    "uint1": 1_900_000_001,
    "uint2": 1_900_000_003,
    "uint4": 1_900_000_005,
    "uint8": 1_900_000_007,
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


def test_pguint_type_catalog_ddl_and_values(live_server):
    admin = live_server.connect_admin()
    table = f"uint_{uuid.uuid4().hex[:8]}"
    try:
        admin.execute(
            f"CREATE TABLE public.{table} (id INTEGER, u1 uint1, "
            f"u2 uint2, u4 mdp.uint4, u8 uint8, u4s _uint4)"
        )

        types = admin.execute(
            "SELECT t.typname, t.oid, t.typtype, t.typcategory, t.typarray, "
            "t.typelem "
            "FROM pg_catalog.pg_type t "
            "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'mdp' "
            "AND t.typname IN ('uint1','uint2','uint4','uint8',"
            "                  '_uint1','_uint2','_uint4','_uint8')"
        ).fetchall()
        by_name = {
            name: (oid, typtype, category, typarray, typelem)
            for name, oid, typtype, category, typarray, typelem in types
        }
        for name, oid in UINT_OIDS.items():
            assert by_name[name][:3] == (oid, "b", "N")
            array_oid = by_name[name][3]
            assert by_name["_" + name] == (
                array_oid,
                "b",
                "A",
                0,
                oid,
            )

        formatted = admin.execute(
            "SELECT format_type(t.oid, NULL), t.typname "
            "FROM pg_catalog.pg_type t "
            "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'mdp' "
            "AND t.typname IN ('uint4', '_uint4') ORDER BY t.typname"
        ).fetchall()
        assert formatted == [
            ("uint4[]", "_uint4"),
            ("uint4", "uint4"),
        ]

        pgjdbc_lookup = admin.execute(
            "SELECT typinput OPERATOR(pg_catalog.=) "
            "'pg_catalog.array_in'::regproc AS is_array, typtype, typname, "
            "pg_type.oid FROM pg_catalog.pg_type "
            "WHERE pg_type.oid OPERATOR(pg_catalog.=) %s "
            "ORDER BY pg_catalog.pg_type_is_visible(pg_type.oid) DESC, "
            "pg_type.oid DESC",
            (UINT_OIDS["uint4"],),
        ).fetchall()
        assert pgjdbc_lookup == [(False, "b", "uint4", UINT_OIDS["uint4"])]
        pgjdbc_array = admin.execute(
            "SELECT typinput OPERATOR(pg_catalog.=) "
            "'pg_catalog.array_in'::regproc AS is_array, typtype, typname, "
            "pg_type.oid FROM pg_catalog.pg_type "
            "WHERE pg_type.oid OPERATOR(pg_catalog.=) %s",
            (by_name["_uint4"][0],),
        ).fetchall()
        assert pgjdbc_array == [
            (True, "b", "_uint4", by_name["_uint4"][0])
        ]

        attributes = admin.execute(
            f"SELECT a.attname, a.atttypid "
            "FROM pg_catalog.pg_attribute a "
            f"WHERE a.attrelid = 'public.{table}'::regclass "
            "AND a.attnum > 0 ORDER BY a.attnum"
        ).fetchall()
        assert attributes[1:] == [
            ("u1", UINT_OIDS["uint1"]),
            ("u2", UINT_OIDS["uint2"]),
            ("u4", UINT_OIDS["uint4"]),
            ("u8", UINT_OIDS["uint8"]),
            ("u4s", by_name["_uint4"][0]),
        ]

        info = admin.execute(
            "SELECT data_type, udt_name, udt_schema "
            "FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s "
            "AND column_name IN ('u4', 'u4s') "
            "ORDER BY column_name",
            (table,),
        ).fetchall()
        assert info == [
            ("USER-DEFINED", "uint4", "mdp"),
            ("ARRAY", "_uint4", "mdp"),
        ]

        ddl = admin.execute(
            f"SELECT mdp_get_ddl('public.{table}')"
        ).fetchone()[0]
        assert "UINTEGER" in ddl
        assert "UINTEGER[]" in ddl
        assert "UBIGINT" in ddl

        admin.execute(
            f"INSERT INTO public.{table} VALUES "
            "(1, 255, 65535, 4294967295, 18446744073709551615, "
            "[1, 4294967295]) WAIT 10"
        )
        cursor = admin.execute(
            f"SELECT u1, u2, u4, u8, u4s FROM public.{table}"
        )
        assert [column.type_code for column in cursor.description] == [
            UINT_OIDS["uint1"],
            UINT_OIDS["uint2"],
            UINT_OIDS["uint4"],
            UINT_OIDS["uint8"],
            by_name["_uint4"][0],
        ]
        row = cursor.fetchone()
        # psycopg has no decoder for the custom pguint OIDs.  The server
        # sends text, which also lets JDBC/DBeaver resolve the type via
        # pg_type and keep the full unsigned range.
        assert [str(value) for value in row[:4]] == [
            "255",
            "65535",
            "4294967295",
            "18446744073709551615",
        ]
        assert str(row[4]) in ("{1,4294967295}", "[1, 4294967295]")

        # DBeaver-style array type spelling is accepted by the DDL parser
        # even though the catalog keeps the native DuckDB list type.
        other = f"uint_dbeaver_{uuid.uuid4().hex[:8]}"
        admin.execute(
            f"CREATE TABLE public.{other} (u4s _uint4, u4s2 uint4[])"
        )
        admin.execute(f"DROP TABLE public.{other}")
    finally:
        try:
            admin.execute(f"DROP TABLE IF EXISTS public.{table}")
        except Exception:
            pass
        admin.close()
