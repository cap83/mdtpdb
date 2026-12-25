"""Native PostgreSQL ENUM types: catalog metadata, OIDs, arrays and DML."""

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
        reason="requires the patched riffq wheel for native enum OIDs",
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


def _type_info(admin, name: str):
    row = admin.execute(
        "SELECT t.oid, t.typtype, t.typcategory, t.typarray "
        "FROM pg_catalog.pg_type t "
        "JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace "
        "WHERE n.nspname = 'public' AND t.typname = %s",
        (name,),
    ).fetchone()
    assert row is not None
    return row


def test_named_enum_metadata_oids_arrays_and_dml(live_server):
    admin = live_server.connect_admin()
    enum_name = f"mood_{uuid.uuid4().hex[:8]}"
    table = f"enum_table_{uuid.uuid4().hex[:8]}"
    qualified = f"public.{table}"
    try:
        admin.execute(
            f"CREATE TYPE {enum_name} AS ENUM ('sad', 'ok', 'happy')"
        )
        oid, typtype, typecategory, array_oid = _type_info(admin, enum_name)
        assert typtype == "e"
        assert typecategory == "E"
        assert oid >= 16384
        assert array_oid >= 16384 and array_oid != oid

        array_row = _type_info(admin, f"_{enum_name}")
        assert array_row[0] == array_oid
        assert array_row[2] == "A"

        labels = admin.execute(
            "SELECT enumlabel FROM pg_catalog.pg_enum "
            "WHERE enumtypid = %s ORDER BY enumsortorder",
            (oid,),
        ).fetchall()
        assert [label for (label,) in labels] == ["sad", "ok", "happy"]

        cursor = admin.execute(
            f"SELECT CAST('ok' AS {enum_name}) AS value"
        )
        assert cursor.description[0].type_code == oid
        assert cursor.fetchone()[0] == "ok"

        cursor = admin.execute(
            f"SELECT ARRAY['sad', 'happy']::{enum_name}[] AS values"
        )
        assert cursor.description[0].type_code == array_oid
        # psycopg only has decoders for built-in OIDs; a custom enum array
        # OID arrives as the standard PostgreSQL array literal, while clients
        # that load pg_type (pgJDBC/DBeaver) can decode it using the metadata.
        value = cursor.fetchone()[0]
        assert value in (["sad", "happy"], "{sad,happy}")

        admin.execute(
            f"CREATE TABLE {qualified} (id INTEGER, m {enum_name}, "
            f"ms {enum_name}[])"
        )
        admin.execute(
            f"INSERT INTO {qualified} VALUES "
            "(1, 'happy', ARRAY['sad', 'ok']) WAIT 10"
        )
        cursor = admin.execute(f"SELECT id, m, ms FROM {qualified}")
        assert [column.type_code for column in cursor.description] == [
            23,
            oid,
            array_oid,
        ]
        row = cursor.fetchone()
        assert row[:2] == (1, "happy")
        assert row[2] in (["sad", "ok"], "{sad,ok}")

        info = admin.execute(
            "SELECT data_type, udt_name, udt_schema "
            "FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s "
            "ORDER BY ordinal_position",
            (table,),
        ).fetchall()
        assert info[1] == ("USER-DEFINED", enum_name, "public")
        assert info[2][0] == "ARRAY"
        assert info[2][1] == f"_{enum_name}"

        admin.execute(
            f"ALTER TYPE {enum_name} ADD VALUE 'ecstatic' AFTER 'happy'"
        )
        admin.execute(
            f"INSERT INTO {qualified} VALUES "
            "(2, 'ecstatic', ARRAY['happy']) WAIT 10"
        )
        cursor = admin.execute(f"SELECT m FROM {qualified} WHERE id = 2")
        assert cursor.description[0].type_code == oid
        assert cursor.fetchone()[0] == "ecstatic"

        with pytest.raises(Exception):
            admin.execute(
                f"INSERT INTO {qualified} VALUES "
                "(3, 'not-a-label', NULL) WAIT 10"
            )

        ddl = admin.execute(f"SELECT mdp_get_ddl('{qualified}')").fetchone()[0]
        assert "ENUM('sad', 'ok', 'happy', 'ecstatic')" in ddl

        dbeaver_table = f"enum_dbeaver_{uuid.uuid4().hex[:8]}"
        try:
            admin.execute(
                f"CREATE TABLE public.{dbeaver_table} "
                f"(m public.{enum_name}, ms _{enum_name})"
            )
            ddl = admin.execute(
                f"SELECT mdp_get_ddl('public.{dbeaver_table}')"
            ).fetchone()[0]
            assert f"ENUM('sad', 'ok', 'happy', 'ecstatic')" in ddl
        finally:
            try:
                admin.execute(f"DROP TABLE public.{dbeaver_table}")
            except Exception:
                pass

        with pytest.raises(Exception):
            admin.execute(f"DROP TYPE {enum_name}")
    finally:
        try:
            admin.execute(f"DROP TABLE {qualified}")
        except Exception:
            pass
        try:
            admin.execute(f"DROP TYPE {enum_name} CASCADE")
        except Exception:
            pass
        admin.close()


def test_inline_enum_auto_type_and_ctas(live_server):
    admin = live_server.connect_admin()
    table = f"inline_{uuid.uuid4().hex[:8]}"
    ctas = f"ctas_enum_{uuid.uuid4().hex[:8]}"
    try:
        admin.execute(
            f"CREATE TABLE public.{table} (id INTEGER, e ENUM('red', 'green'))"
        )
        cursor = admin.execute(f"SELECT e FROM public.{table}")
        oid = cursor.description[0].type_code
        assert oid >= 16384
        name = admin.execute(
            "SELECT typname FROM pg_catalog.pg_type WHERE oid = %s", (oid,)
        ).fetchone()[0]
        assert name.startswith("enum_")

        admin.execute(
            f"CREATE TABLE public.{ctas} AS SELECT 1 AS id, "
            "CAST('large' AS ENUM('small', 'large')) AS size"
        )
        cursor = admin.execute(f"SELECT size FROM public.{ctas}")
        assert cursor.description[0].type_code >= 16384
        assert cursor.fetchone()[0] == "large"
        ddl = admin.execute(
            f"SELECT mdp_get_ddl('public.{ctas}')"
        ).fetchone()[0]
        assert "ENUM('small', 'large')" in ddl
    finally:
        for name in (table, ctas):
            try:
                admin.execute(f"DROP TABLE public.{name}")
            except Exception:
                pass
        admin.close()
