# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""DBeaver-style PostgreSQL DDL uses internal underscore array type names."""

from __future__ import annotations

import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import LiveServer

pytestmark = pytest.mark.integration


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


def test_dbeaver_underscore_array_types_create_table(live_server):
    admin = live_server.connect_admin()
    table = f"dbeaver_arrays_{uuid.uuid4().hex[:8]}"
    try:
        admin.execute(
            f"""CREATE TABLE public.{table} (
                id int8 NULL,
                bools _bool NULL,
                tinyints _int2 NULL,
                smallints _int2 NULL,
                ints _int4 NULL,
                bigs _int8 NULL,
                floats _float4 NULL,
                doubles _float8 NULL,
                nums _numeric NULL,
                texts _text NULL,
                blobs _bytea NULL,
                dates _date NULL,
                times _time NULL,
                timestamps _timestamp NULL,
                timestamptzs _timestamptz NULL,
                uuids _uuid NULL,
                jsons _json NULL,
                nested_ints _int4 NULL,
                nested_texts _text NULL
            )"""
        )
        columns = admin.execute(
            "SELECT column_name, data_type, udt_name "
            "FROM information_schema.columns "
            f"WHERE table_schema='public' AND table_name='{table}' "
            "ORDER BY ordinal_position"
        ).fetchall()
        assert len(columns) == 19
        assert columns[0] == ("id", "bigint", "int8")
        by_name = {name: (data_type, udt_name) for name, data_type, udt_name in columns}
        assert by_name["bools"] == ("ARRAY", "_bool")
        assert by_name["ints"] == ("ARRAY", "_int4")
        assert by_name["texts"] == ("ARRAY", "_text")
        assert by_name["timestamptzs"] == ("ARRAY", "_timestamptz")
        assert by_name["jsons"] == ("ARRAY", "_json")

        ddl = admin.execute(
            f"SELECT mdp_get_ddl('main.public.{table}')"
        ).fetchone()[0]
        for expected in (
            "BOOLEAN[]",
            "SMALLINT[]",
            "INTEGER[]",
            "BIGINT[]",
            "FLOAT[]",
            "DOUBLE[]",
            "DECIMAL",
            "BLOB[]",
            "DATE[]",
            "TIME[]",
            "TIMESTAMP[]",
            "TIMESTAMP WITH TIME ZONE[]",
            "UUID[]",
            "JSON[]",
        ):
            assert expected in ddl

        admin.execute(
            "CREATE TEMP TABLE dbeaver_tmp_arrays (ints _int4, bools _bool)"
        )
        assert admin.execute(
            "SELECT * FROM dbeaver_tmp_arrays"
        ).fetchone() is None
    finally:
        try:
            admin.execute(f"DROP TABLE IF EXISTS public.{table}")
        except Exception:
            pass
        admin.close()
