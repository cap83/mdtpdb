# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Process-neutral value codec for internal RPC payloads.

The wire format is JSON with explicit markers for paths, datetimes, Arrow
tables, catalog commands, metadata snapshots and resource requests. No Python
objects (and no pickle) cross a process boundary.
"""

from __future__ import annotations

import base64
from dataclasses import is_dataclass
from datetime import datetime
from pathlib import Path

import pyarrow as pa

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.catalog.metadata.codec import decode_metadata, encode_metadata
from mdtpdb.catalog.api.protocol import decode_command, encode_command
from mdtpdb.runtime.resources import ResourceRequest

_MARKER = "__mdtpdb_type__"


def encode_arrow_ipc(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue().to_pybytes()


def decode_arrow_ipc(data: bytes) -> pa.Table:
    return pa.ipc.open_stream(pa.BufferReader(data)).read_all()


def _encode_arrow_table(table: pa.Table) -> dict:
    return {
        _MARKER: "arrow_table",
        "data": base64.b64encode(encode_arrow_ipc(table)).decode("ascii"),
    }


def _decode_arrow_table(data: str) -> pa.Table:
    raw = base64.b64decode(data.encode("ascii"))
    return decode_arrow_ipc(raw)


def encode_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return {
            _MARKER: "bytes",
            "value": base64.b64encode(bytes(value)).decode("ascii"),
        }
    if isinstance(value, Path):
        return {_MARKER: "path", "value": str(value)}
    if isinstance(value, datetime):
        return {_MARKER: "datetime", "value": value.isoformat()}
    if isinstance(value, pa.Schema):
        return {
            _MARKER: "schema",
            "value": base64.b64encode(
                value.serialize().to_pybytes()
            ).decode("ascii"),
        }
    if isinstance(value, pa.Table):
        return _encode_arrow_table(value)
    if isinstance(value, Metadata):
        return {_MARKER: "metadata", "value": encode_metadata(value)}
    if isinstance(value, ResourceRequest):
        return {
            _MARKER: "resource_request",
            "value": {
                "memory_bytes": value.memory_bytes,
                "threads": value.threads,
                "clear_memory": value.clear_memory,
                "clear_threads": value.clear_threads,
            },
        }
    if isinstance(value, (list, tuple)):
        return [encode_value(item) for item in value]
    if isinstance(value, set):
        return {_MARKER: "set", "value": [encode_value(item) for item in value]}
    if isinstance(value, dict):
        return {str(key): encode_value(item) for key, item in value.items()}
    if is_dataclass(value):
        return {_MARKER: "command", "value": encode_command(value)}
    raise TypeError(f"unsupported RPC value: {type(value).__name__}")


def decode_value(value):
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    if isinstance(value, dict):
        marker = value.get(_MARKER)
        if marker == "path":
            return Path(value["value"])
        if marker == "datetime":
            return datetime.fromisoformat(value["value"])
        if marker == "bytes":
            return base64.b64decode(value["value"].encode("ascii"))
        if marker == "schema":
            return pa.ipc.read_schema(
                pa.BufferReader(
                    base64.b64decode(value["value"].encode("ascii"))
                )
            )
        if marker == "arrow_table":
            return _decode_arrow_table(value["data"])
        if marker == "metadata":
            return decode_metadata(value["value"])
        if marker == "resource_request":
            payload = value["value"]
            return ResourceRequest(
                memory_bytes=payload.get("memory_bytes"),
                threads=payload.get("threads"),
                clear_memory=bool(payload.get("clear_memory")),
                clear_threads=bool(payload.get("clear_threads")),
            )
        if marker == "command":
            return decode_command(value["value"])
        if marker == "set":
            return {decode_value(item) for item in value["value"]}
        return {key: decode_value(item) for key, item in value.items()}
    return value
