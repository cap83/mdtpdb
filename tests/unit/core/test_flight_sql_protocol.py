"""Unit contracts for standard Arrow Flight SQL support."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pytest

from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.protocols.flight_sql.protocol import (
    PREPARED_CLOSE,
    PREPARED_CREATE,
    pack_any,
    unpack_any,
    unpack_command,
)
from mdtpdb.protocols.flight_sql.service import FlightSqlService
from mdtpdb.system_views.registry import SYSTEM_VIEWS


def _worker(user: str = "alice", session_id: str = "s-1"):
    return SimpleNamespace(
        session=SimpleNamespace(
            user=user,
            session_id=session_id,
            current_db="main",
        )
    )


def _service(metadata):
    server = SimpleNamespace(
        metadata=metadata,
        _lock=threading.RLock(),
    )
    return FlightSqlService(server)


def test_flight_sql_command_detection_and_legacy_sql():
    query = fs.CommandStatementQuery(query="select 1")
    packed = pack_any(query)
    name, message = unpack_command(packed)
    assert name == "CommandStatementQuery"
    assert message.query == "select 1"
    assert unpack_command(b"SELECT 1") is None


def test_catalog_metadata_tables_and_sql_info(metadata_snapshot):
    service = _service(metadata_snapshot)
    worker = _worker()

    catalogs = service.metadata(
        pack_any(fs.CommandGetCatalogs()),
        worker,
    )
    assert catalogs.to_pydict() == {"catalog_name": ["main"]}
    assert catalogs.schema.field("catalog_name").nullable is False
    db_schemas = service.metadata(
        pack_any(fs.CommandGetDbSchemas()),
        worker,
    )
    assert db_schemas.schema.field("db_schema_name").nullable is False

    tables = service.metadata(
        pack_any(fs.CommandGetTables(include_schema=True)),
        worker,
    )
    table_data = tables.to_pydict()
    index = table_data["table_name"].index("orders")
    assert table_data["table_type"][index] == "TABLE"
    assert table_data["table_type"].count("VIEW") >= len(SYSTEM_VIEWS)
    assert "users" in table_data["table_name"]
    schema = pa.ipc.read_schema(
        pa.py_buffer(table_data["table_schema"][index])
    )
    assert schema.names == ["id"]

    sql_info = service.metadata(
        pack_any(fs.CommandGetSqlInfo()),
        worker,
    )
    values = sql_info.to_pydict()
    by_name = dict(zip(values["info_name"], values["value"]))
    assert by_name[fs.SqlInfo.FLIGHT_SQL_SERVER_NAME] == "MDTPDB"
    assert by_name[fs.SqlInfo.FLIGHT_SQL_SERVER_SQL] is True


def test_prepared_parameter_schema(metadata_snapshot):
    from mdtpdb.catalog.metadata.model import ColumnMetadata, TableMetadata

    database = metadata_snapshot.databases["main"]
    schema = database.schemas["public"]
    table = TableMetadata(
        schema_id=schema.id,
        name="params",
        location=str(Path.cwd() / "data" / "params"),
    )
    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="id",
            data_type="BIGINT",
            ordinal=0,
        )
    )
    table.add_column(
        ColumnMetadata(
            table_id=0,
            name="name",
            data_type="VARCHAR",
            ordinal=1,
        )
    )
    schema.add_table(table)
    metadata_snapshot.resolve_links()

    service = _service(metadata_snapshot)
    worker = _worker()
    created = unpack_any(
        service.action(
            PREPARED_CREATE,
            pack_any(
                fs.ActionCreatePreparedStatementRequest(
                    query=(
                        "INSERT INTO public.params (id, name) "
                        "VALUES (?, ?)"
                    )
                )
            ),
            worker,
        ),
        fs.ActionCreatePreparedStatementResult,
    )
    parameter_schema = pa.ipc.read_schema(
        pa.py_buffer(created.parameter_schema)
    )
    assert parameter_schema.names == ["0", "1"]
    assert parameter_schema.field("0").type == pa.int64()
    assert parameter_schema.field("1").type == pa.string()

    selected = unpack_any(
        service.action(
            PREPARED_CREATE,
            pack_any(
                fs.ActionCreatePreparedStatementRequest(
                    query="SELECT ? AS x, ? AS y"
                )
            ),
            worker,
        ),
        fs.ActionCreatePreparedStatementResult,
    )
    selected_schema = pa.ipc.read_schema(
        pa.py_buffer(selected.parameter_schema)
    )
    assert selected_schema.names == ["0", "1"]
    assert all(
        field.type == pa.string() for field in selected_schema
    )


def test_prepared_statement_actions_and_handle_lifetime(metadata_snapshot):
    service = _service(metadata_snapshot)
    worker = _worker()
    created = service.action(
        PREPARED_CREATE,
        pack_any(
            fs.ActionCreatePreparedStatementRequest(
                query="SELECT 1"
            )
        ),
        worker,
    )
    result = unpack_any(created, fs.ActionCreatePreparedStatementResult)
    assert result.prepared_statement_handle
    assert result.is_update is False
    assert service.prepared_sql(result.prepared_statement_handle, worker) == "SELECT 1"

    service.action(
        PREPARED_CLOSE,
        pack_any(
            fs.ActionClosePreparedStatementRequest(
                prepared_statement_handle=result.prepared_statement_handle
            )
        ),
        worker,
    )
    try:
        service.prepared_sql(result.prepared_statement_handle, worker)
    except RuntimeError:
        pass
    else:
        raise AssertionError("closed prepared statement was still found")


def test_prepared_parameter_binding(metadata_snapshot):
    service = _service(metadata_snapshot)
    worker = _worker()
    created = unpack_any(
        service.action(
            PREPARED_CREATE,
            pack_any(
                fs.ActionCreatePreparedStatementRequest(
                    query="SELECT ? AS x, ? AS y"
                )
            ),
            worker,
        ),
        fs.ActionCreatePreparedStatementResult,
    )
    handle = created.prepared_statement_handle
    service.bind_prepared(
        handle,
        pa.table(
            {
                "0": pa.array([42], type=pa.int64()),
                "1": pa.array(["hello"], type=pa.string()),
            }
        ),
        worker,
    )
    assert service.prepared_sql(handle, worker) == (
        "SELECT 42 AS x, 'hello' AS y"
    )
    service.bind_prepared(
        handle,
        pa.table(
            {
                "0": pa.array([1, 2], type=pa.int64()),
                "1": pa.array(["a", "b"], type=pa.string()),
            }
        ),
        worker,
    )
    assert service.prepared_sqls(handle, worker) == [
        "SELECT 1 AS x, 'a' AS y",
        "SELECT 2 AS x, 'b' AS y",
    ]
    with pytest.raises(RuntimeError):
        service.prepared_sql(handle, worker)
