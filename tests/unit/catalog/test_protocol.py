import pytest

from mdtpdb.catalog.api.commands import (
    AlterDefaultPrivileges,
    AlterObjectRename,
    AlterObjectSchema,
    AlterOwner,
    AlterPartition,
    AlterPartitionPolicy,
    CreateDatabase,
    CreateSchema,
    CreateTable,
    CreateTableAs,
    CreateView,
    DetachTable,
    Drop,
    Grant,
    PartitionTable,
    ReassignOwned,
    RegisterTable,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    TruncateTable,
)
from mdtpdb.catalog.api.protocol import (
    RpcRequest,
    CatalogProtocolError,
    decode_command,
    decode_request,
    encode_command,
    encode_request,
)


def test_catalog_commands_roundtrip():
    commands = [
        AlterDefaultPrivileges(
            owner="alice",
            schemas=["sales"],
            privileges=["SELECT"],
            object_kind="table",
            grantees=["bob"],
            revoke=False,
            grantable=True,
        ),
        AlterObjectSchema(
            kind="table",
            parts=["main", "public", "orders"],
            new_schema="sales",
        ),
        AlterObjectRename(
            kind="table",
            parts=["main", "public", "orders"],
            new_name="orders_renamed",
        ),
        AlterOwner(
            kind="view",
            parts=["main", "public", "orders_view"],
            owner="alice",
        ),
        AlterPartition(
            parts=["main", "public", "orders"],
            action="add",
            name="2026-01",
            lower="2026-01-01",
            upper="2026-02-01",
            values=[],
            target=None,
        ),
        AlterPartitionPolicy(
            parts=["main", "public", "events"],
            interval="1 day",
            retention="7 days",
        ),
        CreateDatabase(
            name="analytics",
            location="/tmp/analytics",
            if_not_exists=True,
        ),
        CreateSchema(name="sales", if_not_exists=True),
        CreateTable(
            parts=["main", "public", "orders"],
            columns_sql="(id BIGINT)",
            if_not_exists=True,
            partition_strategy="range",
            partition_column="id",
        ),
        CreateTableAs(
            parts=["main", "public", "summary"],
            select_sql="select 1 as id",
            if_not_exists=False,
            replace=True,
        ),
        CreateView(
            parts=["main", "public", "v"],
            sql="select 1 as id",
        ),
        DetachTable(parts=["main", "public", "orders"], target="/tmp/orders"),
        Drop(parts=["main", "public", "orders"], kind="table", if_exists=True),
        Grant(
            parts=["main", "public", "orders"],
            user="alice",
            privileges=["SELECT", "INSERT"],
            object_kind="table",
            revoke=False,
        ),
        PartitionTable(
            parts=["main", "public", "events"],
            strategy="range",
            column="event_date",
            interval="1 day",
        ),
        ReassignOwned(old_owner="alice", new_owner="bob"),
        RegisterTable(
            parts=["main", "public", "external"],
            location="/tmp/external",
            tags=["raw"],
        ),
        ShowDatabases(),
        ShowSchemas(),
        ShowTables(),
        TruncateTable(parts=["main", "public", "orders"], if_exists=True),
    ]

    for command in commands:
        payload = encode_command(command)
        assert payload["protocol"] == 1
        assert decode_command(payload) == command


def test_rpc_request_envelope_roundtrip():
    message = encode_request(
        "execute",
        {"command": encode_command(ShowTables())},
        request_id="req-1",
    )
    assert message == {
        "protocol": 1,
        "request_id": "req-1",
        "op": "execute",
        "payload": {"command": {"protocol": 1, "kind": "ShowTables", "data": {}}},
    }
    request = decode_request(message)
    assert request == RpcRequest(
        op="execute",
        payload={"command": {"protocol": 1, "kind": "ShowTables", "data": {}}},
        request_id="req-1",
    )
    generated = encode_request("resolve", {})
    assert generated["request_id"]


def test_rpc_request_rejects_invalid_envelope():
    with pytest.raises(CatalogProtocolError, match="payload must be an object"):
        encode_request("execute", [])
    with pytest.raises(CatalogProtocolError, match="operation name"):
        encode_request("", {})
    with pytest.raises(CatalogProtocolError, match="protocol version"):
        decode_request({"protocol": 2, "request_id": "x", "op": "execute", "payload": {}})
    with pytest.raises(CatalogProtocolError, match="request id"):
        decode_request({"protocol": 1, "request_id": "", "op": "execute", "payload": {}})


def test_catalog_command_rejects_unknown_kind_and_invalid_fields():
    with pytest.raises(CatalogProtocolError, match="unknown catalog command"):
        decode_command({"protocol": 1, "kind": "NoSuchCommand", "data": {}})

    with pytest.raises(CatalogProtocolError, match="missing catalog command"):
        decode_command({"protocol": 1, "kind": "CreateSchema", "data": {}})

    with pytest.raises(CatalogProtocolError, match="unsupported catalog"):
        encode_command(object())
