# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Wire helpers for the typed MDTP Flight API."""

from __future__ import annotations

from google.protobuf.any_pb2 import Any as PbAny
from google.protobuf.message import DecodeError

COMMAND_ACTION = "mdtpdb.flight.Command"


class MdtpFlightProtocolError(RuntimeError):
    """The bytes looked like an MDTP Flight message but could not be decoded."""


def pack_message(message) -> bytes:
    """Serialize one protobuf message inside a ``google.protobuf.Any``."""

    envelope = PbAny()
    envelope.Pack(message)
    return envelope.SerializeToString()


def unpack_result(raw: bytes, message_type: type):
    """Unpack an ``Any``-wrapped command result, accepting a raw message."""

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
    if envelope.type_url.startswith("type.googleapis.com/mdtpdb.flight."):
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
