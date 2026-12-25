# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server-side DDL scripting through PostgreSQL and Arrow Flight SQL."""

from __future__ import annotations

import os
import uuid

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
from live_server import ADMIN_PASSWORD, LiveServer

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


def _column_types(admin, table):
    return admin.execute(
        "SELECT column_name, data_type, udt_name "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s "
        "ORDER BY ordinal_position",
        (table,),
    ).fetchall()


def test_mdp_get_ddl_roundtrip_and_flight(live_server):
    admin = live_server.connect_admin()
    name = f"ddl_types_{uuid.uuid4().hex[:8]}"
    copy = f"{name}_copy"
    view = f"ddl_view_{uuid.uuid4().hex[:8]}"
    try:
        admin.execute(
            f"CREATE TABLE public.{name} ("
            "id BIGINT NOT NULL, "
            "bools BOOLEAN[], "
            "ints INTEGER[], "
            "bigs BIGINT[], "
            "nums DECIMAL(10,2)[], "
            "texts VARCHAR[], "
            "dates DATE[], "
            "timestamps TIMESTAMPTZ[], "
            "uuids UUID[], "
            "jsons JSON[], "
            "nested INTEGER[][], "
            "nested_texts VARCHAR[][]"
            ")"
        )
        ddl_row = admin.execute(
            f"SELECT mdp_get_ddl('public.{name}') AS ddl"
        )
        assert ddl_row.description[0].name == "ddl"
        ddl = ddl_row.fetchone()[0]
        assert f'CREATE TABLE "main"."public"."{name}" (' in ddl
        for expected in (
            '"bools" BOOLEAN[]',
            '"ints" INTEGER[]',
            '"bigs" BIGINT[]',
            '"nums" DECIMAL(10,2)[]',
            '"texts" VARCHAR[]',
            '"dates" DATE[]',
            '"timestamps" TIMESTAMP WITH TIME ZONE[]',
            '"uuids" UUID[]',
            '"jsons" JSON[]',
            '"nested" INTEGER[][]',
            '"nested_texts" VARCHAR[][]',
        ):
            assert expected in ddl
        assert "_int4" not in ddl
        assert "ARRAY" not in ddl

        # The generated script must be executable and preserve all types.
        admin.execute(
            ddl.replace(
                f'"main"."public"."{name}"',
                f'"main"."public"."{copy}"',
            )
        )
        assert _column_types(admin, name) == _column_types(admin, copy)

        prepared = admin.execute(
            f"SELECT mdp_get_ddl('public.{name}') AS ddl",
            prepare=True,
        )
        assert prepared.fetchone()[0] == ddl

        # Alias function name and explicit output column.
        script = admin.execute(
            f"SELECT mdp_script_ddl('main.public.{name}') AS \"Script\""
        )
        assert script.description[0].name == "Script"
        assert script.fetchone()[0] == ddl

        admin.execute(
            f"CREATE VIEW public.{view} AS "
            f"SELECT id, ints FROM public.{name}"
        )
        view_ddl = admin.execute(
            f"SELECT mdp_get_ddl('public.{view}')"
        ).fetchone()[0]
        assert view_ddl.startswith(
            f'CREATE VIEW "main"."public"."{view}" AS\n'
        )

        client = MdtpFlightClient(live_server.flight_uri)
        try:
            client.login(
                user="admin",
                password=ADMIN_PASSWORD,
                database="main",
            )
            flight_table = client.query(
                f"SELECT mdp_get_ddl('public.{name}') AS ddl"
            )
            assert flight_table.to_pydict()["ddl"][0] == ddl

            flight_view_table = client.query(
                f"SELECT mdp_get_ddl('public.{view}') AS ddl"
            )
            assert flight_view_table.to_pydict()["ddl"][0] == view_ddl

            prepared = unpack_any(
                next(
                    client.client.do_action(
                        flight.Action(
                            PREPARED_CREATE,
                            pack_any(
                                fs.ActionCreatePreparedStatementRequest(
                                    query=(
                                        f"SELECT mdp_get_ddl("
                                        f"'public.{name}') AS ddl"
                                    )
                                )
                            ),
                        )
                    )
                ).body.to_pybytes(),
                fs.ActionCreatePreparedStatementResult,
            )
            info = client.client.get_flight_info(
                flight.FlightDescriptor.for_command(
                    pack_any(
                        fs.CommandPreparedStatementQuery(
                            prepared_statement_handle=(
                                prepared.prepared_statement_handle
                            )
                        )
                    )
                )
            )
            result = client.client.do_get(
                info.endpoints[0].ticket
            ).read_all()
            assert result.to_pydict()["ddl"][0] == ddl
        finally:
            try:
                client.logout()
            except Exception:
                pass
    finally:
        for object_name, kind in (
            (view, "VIEW"),
            (copy, "TABLE"),
            (name, "TABLE"),
        ):
            try:
                admin.execute(f"DROP {kind} public.{object_name}")
            except Exception:
                pass
        admin.close()
