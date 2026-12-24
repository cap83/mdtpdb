# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for typed MDTP Flight protobuf helpers."""

from __future__ import annotations

import pytest

from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as api
from mdtpdb.protocols.mdtp_flight.protocol import (
    ACTION_COMMANDS,
    COMMAND_ACTION,
    READ_COMMANDS,
    MdtpFlightProtocolError,
    pack_message,
    unpack_command,
    unpack_result,
)


def test_typed_read_and_action_command_detection():
    raw = pack_message(api.GetServerInfoRequest())
    parsed = unpack_command(
        raw,
        allowed=READ_COMMANDS,
        description="read command",
    )
    assert parsed is not None
    assert parsed[0] == "GetServerInfoRequest"
    assert isinstance(parsed[1], api.GetServerInfoRequest)

    request = api.SetSessionResourcesRequest(threads=1)
    action_raw = pack_message(request)
    parsed = unpack_command(
        action_raw,
        allowed=ACTION_COMMANDS,
        description="command",
    )
    assert parsed is not None
    assert parsed[0] == "SetSessionResourcesRequest"
    assert parsed[1].threads == 1

    with pytest.raises(MdtpFlightProtocolError):
        unpack_command(
            raw,
            allowed=ACTION_COMMANDS,
            description="command",
        )

    assert unpack_command(
        b"select 1",
        allowed=READ_COMMANDS,
        description="read command",
    ) is None


def test_typed_command_result_roundtrip():
    detail = api.SetSessionResourcesResult(
        resources=api.SessionResources(
            memory_limit_bytes=123,
            threads=2,
            resource_mode="requested",
            requested_memory_bytes=123,
            requested_threads=2,
        )
    )
    result = api.CommandResult(
        message="updated",
        affected=1,
    )
    result.detail.Pack(detail)
    parsed = unpack_result(pack_message(result), api.CommandResult)
    assert parsed.message == "updated"
    assert parsed.affected == 1
    assert parsed.detail.type_url == (
        "type.googleapis.com/mdtpdb.flight.SetSessionResourcesResult"
    )
    assert COMMAND_ACTION == "mdtpdb.flight.Command"
