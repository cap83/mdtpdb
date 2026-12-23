"""Unit contracts for standard Arrow Flight SQL support."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pyarrow as pa

from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs
from mdtpdb.protocols.flight_sql.protocol import (
    PREPARED_CLOSE,
    PREPARED_CREATE,
    pack_any,
    unpack_any,
    unpack_command,
)
from mdtpdb.protocols.flight_sql.service import FlightSqlService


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

    tables = service.metadata(
        pack_any(fs.CommandGetTables(include_schema=True)),
        worker,
    )
    assert tables.to_pydict()["table_name"] == ["orders"]
    assert tables.to_pydict()["table_type"] == ["TABLE"]
    schema = pa.ipc.read_schema(
        pa.py_buffer(tables.to_pydict()["table_schema"][0])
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
