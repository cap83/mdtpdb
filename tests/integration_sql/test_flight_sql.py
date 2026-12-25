"""Live Arrow Flight SQL contract tests.

The tests use the standard Flight SQL protobuf envelopes through the regular
Flight client, while authentication still follows the MDTPDB login/session
API.
"""

from __future__ import annotations

import os

import pyarrow as pa
import pytest
from pyarrow import flight

psycopg = pytest.importorskip("psycopg")

from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.protocols.flight_sql import Flight_pb2 as fp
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


def _descriptor(command):
    return flight.FlightDescriptor.for_command(pack_any(command))


def _table(client, command):
    info = client.client.get_flight_info(_descriptor(command))
    return client.client.do_get(info.endpoints[0].ticket).read_all()


def _update(client, sql) -> int:
    writer, reader = client.client.do_put(
        _descriptor(fs.CommandStatementUpdate(query=sql)),
        pa.schema([]),
    )
    writer.done_writing()
    metadata = reader.read()
    writer.close()
    result = fs.DoPutUpdateResult()
    if metadata is not None:
        result.ParseFromString(metadata.to_pybytes())
    return result.record_count


def _prepared_update(client, handle: bytes) -> int:
    writer, reader = client.client.do_put(
        _descriptor(
            fs.CommandPreparedStatementUpdate(
                prepared_statement_handle=handle
            )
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


def _prepared_update_parameters(client, handle: bytes, table: pa.Table) -> int:
    writer, reader = client.client.do_put(
        _descriptor(
            fs.CommandPreparedStatementUpdate(
                prepared_statement_handle=handle
            )
        ),
        table.schema,
    )
    writer.write_table(table)
    writer.done_writing()
    metadata = reader.read()
    writer.close()
    result = fs.DoPutUpdateResult()
    if metadata is not None:
        result.ParseFromString(metadata.to_pybytes())
    return result.record_count


def _ingest(
    client,
    table: pa.Table,
    name: str,
    *,
    if_exists: int = fs.CommandStatementIngest.TableDefinitionOptions.TABLE_EXISTS_OPTION_APPEND,
) -> int:
    options = fs.CommandStatementIngest.TableDefinitionOptions(
        if_not_exist=fs.CommandStatementIngest.TableDefinitionOptions.TABLE_NOT_EXIST_OPTION_CREATE,
        if_exists=if_exists,
    )
    command = fs.CommandStatementIngest(
        catalog="main",
        schema="public",
        table=name,
        table_definition_options=options,
    )
    writer, reader = client.client.do_put(
        _descriptor(command),
        table.schema,
    )
    writer.write_table(table)
    writer.done_writing()
    metadata = reader.read()
    writer.close()
    result = fs.DoPutUpdateResult()
    if metadata is not None:
        result.ParseFromString(metadata.to_pybytes())
    return result.record_count


def test_flight_sql_abandoned_result_does_not_leak_to_next_query(live_server):
    pg = live_server.connect_admin()
    pg.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(user="admin", password=ADMIN_PASSWORD, database="main")

        # A client may obtain a ticket and abandon the stream before DoGet.
        # The next query in the same session must not receive stale slots.
        info = client.client.get_flight_info(
            _descriptor(
                fs.CommandStatementQuery(
                    query="SELECT range AS x FROM range(20000)"
                )
            )
        )
        assert info.endpoints

        assert _table(
            client,
            fs.CommandStatementQuery(query="SELECT 42 AS answer"),
        ).to_pydict() == {"answer": [42]}

        # A SQL error followed by a new query must also stay isolated.
        with pytest.raises(Exception):
            _table(
                client,
                fs.CommandStatementQuery(
                    query="SELECT * FROM missing_table_after_error"
                ),
            )
        assert _table(
            client,
            fs.CommandStatementQuery(query="SELECT 43 AS answer"),
        ).to_pydict() == {"answer": [43]}
    finally:
        try:
            client.logout()
        except Exception:
            pass


def test_flight_sql_session_setting_function(live_server):
    pg = live_server.connect_admin()
    pg.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        result = _table(
            client,
            fs.CommandStatementQuery(
                query="SELECT mdp_set_setting('TimeZone', 'UTC')"
            ),
        ).to_pylist()[0]
        assert result["name"] == "TimeZone"
        assert result["value"] == "UTC"

        assert _table(
            client,
            fs.CommandStatementQuery(
                query="SELECT mdp_get_setting('TimeZone')"
            ),
        ).to_pylist() == [{"name": "TimeZone", "value": "UTC"}]

        with pytest.raises(Exception):
            _table(
                client,
                fs.CommandStatementQuery(
                    query=(
                        "SELECT mdp_set_setting("
                        "'autoload_known_extensions', 'true')"
                    )
                ),
            )
    finally:
        try:
            client.logout()
        except Exception:
            pass

    pg = live_server.connect()
    try:
        row = pg.execute(
            "SELECT mdp_set_setting('default_order', 'DESC')"
        ).fetchone()
        assert row[0] == "default_order"
        assert row[2] == "DESC"
        assert pg.execute(
            "SELECT mdp_get_setting('default_order')"
        ).fetchone() == ("default_order", "DESC")
    finally:
        pg.close()


def test_flight_sql_discovery_query_and_schema(live_server):
    pg = live_server.connect_admin()
    pg.execute(
        "CREATE TABLE public.flight_sql_orders (id BIGINT, name VARCHAR)"
    )
    pg.execute(
        "INSERT INTO public.flight_sql_orders /* WAIT */ VALUES (1, 'a')"
    )
    pg.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        tables = _table(
            client,
            fs.CommandGetTables(include_schema=True),
        ).to_pydict()
        index = tables["table_name"].index("flight_sql_orders")
        assert tables["table_type"][index] == "TABLE"
        schema = pa.ipc.read_schema(
            pa.py_buffer(tables["table_schema"][index])
        )
        assert schema.names == ["id", "name"]

        result = _table(
            client,
            fs.CommandStatementQuery(
                query="SELECT id, name FROM public.flight_sql_orders"
            ),
        )
        assert result.to_pydict() == {"id": [1], "name": ["a"]}

        schema_result = client.client.get_schema(
            _descriptor(
                fs.CommandStatementQuery(
                    query="SELECT id, name FROM public.flight_sql_orders"
                )
            )
        )
        assert schema_result.schema.names == ["id", "name"]

        info = _table(client, fs.CommandGetSqlInfo())
        values = dict(
            zip(info.to_pydict()["info_name"], info.to_pydict()["value"])
        )
        assert values[fs.SqlInfo.FLIGHT_SQL_SERVER_NAME] == "MDTPDB"
    finally:
        client.logout()


def test_flight_sql_basic_auth_handshake(live_server):
    pg = live_server.connect_admin()
    pg.close()
    raw = flight.FlightClient(live_server.flight_uri)
    try:
        authorization = raw.authenticate_basic_token(
            b"admin",
            ADMIN_PASSWORD.encode(),
        )
        options = flight.FlightCallOptions(headers=[authorization])
        info = raw.get_flight_info(
            _descriptor(fs.CommandGetCatalogs()),
            options=options,
        )
        catalogs = raw.do_get(
            info.endpoints[0].ticket,
            options=options,
        ).read_all()
        assert catalogs.to_pydict()["catalog_name"] == ["main"]

        query_info = raw.get_flight_info(
            _descriptor(
                fs.CommandStatementQuery(query="SELECT 1 AS x")
            ),
            options=options,
        )
        result = raw.do_get(
            query_info.endpoints[0].ticket,
            options=options,
        ).read_all()
        assert result.to_pydict() == {"x": [1]}

        set_result = next(
            raw.do_action(
                flight.Action(
                    "SetSessionOptions",
                    pack_any(
                        fp.SetSessionOptionsRequest(
                            session_options={
                                "catalog": fp.SessionOptionValue(
                                    string_value="main"
                                ),
                                "schema": fp.SessionOptionValue(
                                    string_value="public"
                                ),
                            }
                        )
                    ),
                ),
                options=options,
            )
        )
        errors = unpack_any(
            set_result.body.to_pybytes(),
            fp.SetSessionOptionsResult,
        )
        assert not errors.errors
        get_result = next(
            raw.do_action(
                flight.Action(
                    "GetSessionOptions",
                    pack_any(fp.GetSessionOptionsRequest()),
                ),
                options=options,
            )
        )
        session_options = unpack_any(
            get_result.body.to_pybytes(),
            fp.GetSessionOptionsResult,
        ).session_options
        assert session_options["catalog"].string_value == "main"
        assert session_options["schema"].string_value == "public"

        close_result = next(
            raw.do_action(
                flight.Action(
                    "CloseSession",
                    pack_any(fp.CloseSessionRequest()),
                ),
                options=options,
            )
        )
        closed = unpack_any(
            close_result.body.to_pybytes(),
            fp.CloseSessionResult,
        )
        assert closed.status == fp.CloseSessionResult.Status.CLOSED
    finally:
        raw.close()


def test_flight_sql_extended_type_arrow_schema(live_server):
    admin = live_server.connect_admin()
    admin.close()
    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(user="admin", password=ADMIN_PASSWORD, database="main")
        result = _table(
            client,
            fs.CommandStatementQuery(
                query=(
                    "SELECT CAST('340282366920938463463374607431768211455' "
                    "AS UHUGEINT) AS uh, "
                    "CAST('1' AS BIGNUM) AS b, "
                    "CAST('12:34:56.123456789' AS TIME_NS) AS tn, "
                    "CAST('{\"i\":1}' AS UNION(i INTEGER, v VARCHAR)) AS un, "
                    "[CAST('1' AS UHUGEINT)] AS arr"
                )
            ),
        )
        assert pa.types.is_string(result.schema.field("uh").type)
        assert pa.types.is_string(result.schema.field("b").type)
        tn = result.schema.field("tn").type
        assert pa.types.is_time64(tn) and tn.unit == "ns"
        assert pa.types.is_union(result.schema.field("un").type)
        arr = result.schema.field("arr").type
        assert pa.types.is_list(arr)
        assert pa.types.is_string(arr.value_type)
        assert result.column("uh").to_pylist() == [
            "340282366920938463463374607431768211455"
        ]
        assert result.column("arr").to_pylist() == [["1"]]
    finally:
        client.logout()


def test_flight_sql_updates_prepared_and_bulk_ingest(live_server):
    pg = live_server.connect_admin()
    pg.close()

    client = MdtpFlightClient(live_server.flight_uri)
    try:
        client.login(
            user="admin",
            password=ADMIN_PASSWORD,
            database="main",
        )
        assert _update(
            client,
            "CREATE TABLE public.flight_sql_write (id BIGINT, name VARCHAR)",
        ) == 0
        assert _update(
            client,
            "INSERT INTO public.flight_sql_write VALUES (1, 'a')",
        ) == 1

        created = unpack_any(
            next(
                client.client.do_action(
                    flight.Action(
                        PREPARED_CREATE,
                        pack_any(
                            fs.ActionCreatePreparedStatementRequest(
                                query="INSERT INTO public.flight_sql_write VALUES (2, 'b')"
                            )
                        ),
                    )
                )
            ).body.to_pybytes(),
            fs.ActionCreatePreparedStatementResult,
        )
        assert created.is_update is True
        assert _prepared_update(
            client,
            created.prepared_statement_handle,
        ) == 1

        parameterized_insert = unpack_any(
            next(
                client.client.do_action(
                    flight.Action(
                        PREPARED_CREATE,
                        pack_any(
                            fs.ActionCreatePreparedStatementRequest(
                                query=(
                                    "INSERT INTO public.flight_sql_write "
                                    "(id, name) VALUES (?, ?)"
                                )
                            )
                        ),
                    )
                )
            ).body.to_pybytes(),
            fs.ActionCreatePreparedStatementResult,
        )
        insert_schema = pa.ipc.read_schema(
            pa.py_buffer(parameterized_insert.parameter_schema)
        )
        assert insert_schema.names == ["0", "1"]
        assert insert_schema.field("0").type == pa.int64()
        assert insert_schema.field("1").type == pa.string()
        assert _prepared_update_parameters(
            client,
            parameterized_insert.prepared_statement_handle,
            pa.table(
                {"0": [5], "1": ["e"]},
                schema=insert_schema,
            ),
        ) == 1

        parameterized_query = unpack_any(
            next(
                client.client.do_action(
                    flight.Action(
                        PREPARED_CREATE,
                        pack_any(
                            fs.ActionCreatePreparedStatementRequest(
                                query="SELECT ? AS x, ? AS y"
                            )
                        ),
                    )
                )
            ).body.to_pybytes(),
            fs.ActionCreatePreparedStatementResult,
        )
        writer, reader = client.client.do_put(
            _descriptor(
                fs.CommandPreparedStatementQuery(
                    prepared_statement_handle=parameterized_query.prepared_statement_handle
                )
            ),
            pa.schema(
                [
                    pa.field("0", pa.int64()),
                    pa.field("1", pa.string()),
                ]
            ),
        )
        writer.write_table(
            pa.table(
                {
                    "0": pa.array([42], type=pa.int64()),
                    "1": pa.array(["hello"], type=pa.string()),
                }
            )
        )
        writer.done_writing()
        reader.read()
        writer.close()
        result = _table(
            client,
            fs.CommandPreparedStatementQuery(
                prepared_statement_handle=parameterized_query.prepared_statement_handle
            ),
        )
        assert result.to_pydict() == {"x": [42], "y": ["hello"]}

        assert _ingest(
            client,
            pa.table({"id": [3], "name": ["c"]}),
            "flight_sql_ingest",
        ) == 1
        assert _ingest(
            client,
            pa.table({"id": [4], "name": ["d"]}),
            "flight_sql_ingest",
        ) == 1

        assert _update(
            client,
            "CREATE TABLE public.flight_sql_ctas AS SELECT 1 AS id, 'x' AS name",
        ) == 1
        ctas = _table(
            client,
            fs.CommandStatementQuery(
                query="SELECT * FROM public.flight_sql_ctas"
            ),
        )
        assert ctas.to_pydict() == {"id": [1], "name": ["x"]}

        result = _table(
            client,
            fs.CommandStatementQuery(
                query="SELECT id FROM public.flight_sql_write ORDER BY id"
            ),
        )
        assert result.to_pydict()["id"] == [1, 2, 5]
        ingested = _table(
            client,
            fs.CommandStatementQuery(
                query="SELECT id FROM public.flight_sql_ingest ORDER BY id"
            ),
        )
        assert ingested.to_pydict()["id"] == [3, 4]
    finally:
        client.logout()
