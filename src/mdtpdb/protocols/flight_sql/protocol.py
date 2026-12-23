# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Wire-level helpers for Arrow Flight SQL command messages.

Flight SQL encodes its commands as ``google.protobuf.Any`` values in the
opaque ``FlightDescriptor.command`` or Flight ``Action.body`` bytes.  The
legacy MDTPDB API uses the same opaque fields for raw SQL and JSON actions;
this module provides the unambiguous detection used to keep both APIs on one
Flight listener.
"""

from __future__ import annotations

from google.protobuf import message as _message
from google.protobuf.any_pb2 import Any as PbAny
from google.protobuf.message import DecodeError

from mdtpdb.protocols.flight_sql import FlightSql_pb2 as fs


TYPE_URL_PREFIX = "type.googleapis.com/arrow.flight.protocol.sql."


class FlightSqlProtocolError(RuntimeError):
    """The bytes looked like a Flight SQL message but could not be decoded."""


_COMMAND_TYPES = {
    name: value
    for name, value in vars(fs).items()
    if isinstance(value, type)
    and issubclass(value, _message.Message)
    and getattr(value, "DESCRIPTOR", None) is not None
    and value.DESCRIPTOR.name
    in {
        "CommandGetSqlInfo",
        "CommandGetXdbcTypeInfo",
        "CommandGetCatalogs",
        "CommandGetDbSchemas",
        "CommandGetTables",
        "CommandGetTableTypes",
        "CommandGetPrimaryKeys",
        "CommandGetExportedKeys",
        "CommandGetImportedKeys",
        "CommandGetCrossReference",
        "CommandStatementQuery",
        "CommandStatementSubstraitPlan",
        "CommandPreparedStatementQuery",
        "CommandStatementUpdate",
        "CommandPreparedStatementUpdate",
        "CommandStatementIngest",
    }
}


def pack_any(message: _message.Message) -> bytes:
    """Pack one protobuf message into a Flight SQL ``Any`` envelope."""

    envelope = PbAny()
    envelope.Pack(message)
    return envelope.SerializeToString()


def unpack_any(raw: bytes, message_type: type) -> object:
    """Unpack an ``Any`` body, accepting a direct message as a fallback.

    Flight SQL specifies ``Any`` for action bodies.  A direct-message fallback
    keeps diagnostic/test tooling practical and does not change the standard
    path.
    """

    envelope = PbAny()
    if raw:
        try:
            envelope.ParseFromString(raw)
        except DecodeError:
            envelope = PbAny()
    if envelope.type_url:
        expected = (
            "type.googleapis.com/"
            + message_type.DESCRIPTOR.full_name
        )
        if envelope.type_url == expected:
            message = message_type()
            if not envelope.Unpack(message):
                raise FlightSqlProtocolError(
                    f"cannot unpack {envelope.type_url}"
                )
            return message
        if envelope.type_url.startswith("type.googleapis.com/arrow.flight.protocol."):
            raise FlightSqlProtocolError(
                f"expected {message_type.DESCRIPTOR.name}, "
                f"got {envelope.type_url}"
            )
        # A raw Flight session action message may accidentally parse as an Any
        # with a garbage type_url.  Fall through to direct parsing.

    message = message_type()
    if raw:
        try:
            message.ParseFromString(raw)
        except DecodeError as exc:
            raise FlightSqlProtocolError(
                f"invalid {message_type.DESCRIPTOR.name}: {exc}"
            ) from exc
    return message


def unpack_command(raw: bytes) -> tuple[str, _message.Message] | None:
    """Return ``(name, message)`` for a Flight SQL command, or ``None``.

    ``None`` means the descriptor belongs to the legacy raw-SQL API.  A
    Flight SQL type URL with an unknown message name raises a protocol error
    instead of being sent to the SQL parser.
    """

    if not raw:
        return None
    envelope = PbAny()
    try:
        envelope.ParseFromString(raw)
    except DecodeError:
        return None
    if not envelope.type_url:
        return None
    if not envelope.type_url.startswith(TYPE_URL_PREFIX):
        return None

    name = envelope.type_url[len(TYPE_URL_PREFIX) :]
    message_type = _COMMAND_TYPES.get(name)
    if message_type is None:
        raise FlightSqlProtocolError(
            f"unsupported Flight SQL command: {name}"
        )
    message = message_type()
    if not envelope.Unpack(message):
        raise FlightSqlProtocolError(f"cannot unpack {envelope.type_url}")
    return name, message


# Action type names defined by Flight SQL.  The action body is an Any-wrapped
# request; the result is an Any-wrapped response when the action has a result.
PREPARED_CREATE = "CreatePreparedStatement"
PREPARED_CLOSE = "ClosePreparedStatement"
SET_SESSION_OPTIONS = "SetSessionOptions"
GET_SESSION_OPTIONS = "GetSessionOptions"
CLOSE_SESSION = "CloseSession"
FLIGHT_SQL_ACTIONS = frozenset({PREPARED_CREATE, PREPARED_CLOSE})
FLIGHT_SESSION_ACTIONS = frozenset(
    {SET_SESSION_OPTIONS, GET_SESSION_OPTIONS, CLOSE_SESSION}
)
FLIGHT_SQL_METADATA_COMMANDS = frozenset(
    {
        "CommandGetCatalogs",
        "CommandGetDbSchemas",
        "CommandGetTables",
        "CommandGetTableTypes",
        "CommandGetSqlInfo",
        "CommandGetPrimaryKeys",
        "CommandGetExportedKeys",
        "CommandGetImportedKeys",
        "CommandGetCrossReference",
        "CommandGetXdbcTypeInfo",
    }
)
