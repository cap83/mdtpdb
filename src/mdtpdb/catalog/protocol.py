"""Typed catalog command codec for the future catalog/transaction service.

Catalog DDL commands are simple dataclasses. This module turns them into a
versioned, process-neutral payload so the catalog service can eventually run in
a separate process without sharing Python objects or using pickle on the wire.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from .commands import (
    AlterDefaultPrivileges,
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

CATALOG_PROTOCOL_VERSION = 1


class CatalogProtocolError(ValueError):
    """A catalog protocol payload is malformed or unsupported."""


_COMMAND_TYPES = {
    cls.__name__: cls
    for cls in (
        AlterDefaultPrivileges,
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
}


def _encode_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_encode_value(item) for item in value]
    raise CatalogProtocolError(
        f"unsupported catalog command value: {type(value).__name__}"
    )


def encode_command(command) -> dict[str, Any]:
    """Encode one parsed catalog command."""
    cls = type(command)
    if _COMMAND_TYPES.get(cls.__name__) is not cls:
        raise CatalogProtocolError(
            f"unsupported catalog command type: {cls.__name__}"
        )
    data = {
        field.name: _encode_value(getattr(command, field.name))
        for field in fields(cls)
    }
    return {
        "protocol": CATALOG_PROTOCOL_VERSION,
        "kind": cls.__name__,
        "data": data,
    }


def decode_command(payload: dict[str, Any]):
    """Decode a catalog command payload into its dataclass instance."""
    if not isinstance(payload, dict):
        raise CatalogProtocolError("catalog command payload must be an object")
    if payload.get("protocol") != CATALOG_PROTOCOL_VERSION:
        raise CatalogProtocolError(
            f"unsupported catalog protocol version: {payload.get('protocol')!r}"
        )
    kind = payload.get("kind")
    cls = _COMMAND_TYPES.get(kind)
    if cls is None:
        raise CatalogProtocolError(f"unknown catalog command kind: {kind!r}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise CatalogProtocolError("catalog command data must be an object")
    expected = {field.name for field in fields(cls)}
    unexpected = set(data) - expected
    missing = expected - set(data)
    if unexpected:
        raise CatalogProtocolError(
            "unexpected catalog command fields: "
            + ", ".join(sorted(unexpected))
        )
    if missing:
        raise CatalogProtocolError(
            "missing catalog command fields: " + ", ".join(sorted(missing))
        )
    try:
        return cls(**data)
    except TypeError as exc:
        raise CatalogProtocolError(
            f"invalid catalog command {kind!r}: {exc}"
        ) from exc


__all__ = [
    "CATALOG_PROTOCOL_VERSION",
    "CatalogProtocolError",
    "decode_command",
    "encode_command",
]
