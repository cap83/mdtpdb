# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Typed MDTP Flight API wire helpers.

Read requests travel as an ``Any`` in ``FlightDescriptor.command``. Mutation
requests travel as an ``Any`` in the body of the ``mdtpdb.flight.Command``
action and return an ``Any``-wrapped ``CommandResult``.
"""

from __future__ import annotations

from google.protobuf import message as _message
from google.protobuf.any_pb2 import Any as PbAny
from google.protobuf.message import DecodeError

from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as api

TYPE_URL_PREFIX = "type.googleapis.com/mdtpdb.flight."
COMMAND_ACTION = "mdtpdb.flight.Command"


class MdtpFlightProtocolError(RuntimeError):
    """The bytes looked like an MDTP Flight message but could not be decoded."""


def _command_types(*names: str) -> dict[str, type]:
    return {name: getattr(api, name) for name in names}


READ_COMMANDS = _command_types(
    "GetServerInfoRequest",
    "ListSystemViewsRequest",
    "ListUsersRequest",
    "GetUserRequest",
    "ListRolesRequest",
    "GetRoleRequest",
    "GetSettingsRequest",
    "GetSessionResourcesRequest",
    "GetCompatibilityInfoRequest",
    "NodeListTableFilesRequest",
    "NodeGetTableStatsRequest",
    "NodeExportTableFileRequest",
)

ACTION_COMMANDS = _command_types(
    "SetSessionResourcesRequest",
    "CreateUserRequest",
    "DropUserRequest",
    "SetPasswordRequest",
    "CreateRoleRequest",
    "DropRoleRequest",
    "GrantRoleRequest",
    "RevokeRoleRequest",
    "AlterDefaultPrivilegesRequest",
    "BackupMetadataRequest",
    "ImportDuckDBRequest",
    "ResetDmlWalRequest",
    "CancelQueryRequest",
    "KillSessionRequest",
    "CompactRequest",
)

IMPORT_COMMANDS = _command_types(
    "NodeImportTableFileRequest",
)

READ_COMMAND_NAMES = frozenset(READ_COMMANDS)
ACTION_COMMAND_NAMES = frozenset(ACTION_COMMANDS)
IMPORT_COMMAND_NAMES = frozenset(IMPORT_COMMANDS)


def pack_message(message: _message.Message) -> bytes:
    """Serialize one message inside a ``google.protobuf.Any``."""

    envelope = PbAny()
    envelope.Pack(message)
    return envelope.SerializeToString()


def unpack_command(
    raw: bytes,
    *,
    allowed: dict[str, type],
    description: str,
) -> tuple[str, _message.Message] | None:
    """Decode a custom command, or return ``None`` for another API's bytes."""

    if not raw:
        return None
    envelope = PbAny()
    try:
        envelope.ParseFromString(raw)
    except DecodeError:
        return None
    if not envelope.type_url.startswith(TYPE_URL_PREFIX):
        return None
    name = envelope.type_url[len(TYPE_URL_PREFIX) :]
    message_type = allowed.get(name)
    if message_type is None:
        raise MdtpFlightProtocolError(
            f"unsupported MDTP Flight {description}: {name}"
        )
    message = message_type()
    if not envelope.Unpack(message):
        raise MdtpFlightProtocolError(
            f"cannot unpack MDTP Flight {description}: {name}"
        )
    return name, message


def unpack_result(raw: bytes, message_type: type) -> object:
    """Unpack an ``Any``-wrapped command result, accepting raw messages."""

    envelope = PbAny()
    if raw:
        try:
            envelope.ParseFromString(raw)
        except DecodeError:
            envelope = PbAny()
    expected = "type.googleapis.com/" + message_type.DESCRIPTOR.full_name
    if envelope.type_url == expected:
        message = message_type()
        if not envelope.Unpack(message):
            raise MdtpFlightProtocolError(
                f"cannot unpack {envelope.type_url}"
            )
        return message
    if envelope.type_url.startswith(TYPE_URL_PREFIX):
        raise MdtpFlightProtocolError(
            f"expected {message_type.DESCRIPTOR.name}, "
            f"got {envelope.type_url}"
        )
    message = message_type()
    if not raw:
        return message
    try:
        message.ParseFromString(raw)
    except DecodeError as exc:
        raise MdtpFlightProtocolError(
            f"invalid {message_type.DESCRIPTOR.name}: {exc}"
        ) from exc
    return message
