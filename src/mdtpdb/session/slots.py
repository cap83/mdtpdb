# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Shared-memory slot layout used by session workers and result readers."""

from __future__ import annotations

import struct

import pyarrow as pa

SLOT_SIZE = 8 * 1024 * 1024
SLOTS = 4


def slot_offset(slot: int) -> int:
    return int(slot) * SLOT_SIZE


def _slot_bytes(buffer, slot: int):
    offset = slot_offset(slot)
    size = struct.unpack_from("I", buffer, offset)[0]
    return buffer[offset + 4 : offset + 4 + size]


def read_slot_schema(buffer, slot: int) -> pa.Schema:
    return pa.ipc.open_stream(pa.py_buffer(_slot_bytes(buffer, slot))).schema


def read_slot_batch(buffer, slot: int) -> pa.RecordBatch:
    reader = pa.ipc.open_stream(pa.py_buffer(_slot_bytes(buffer, slot)))
    return reader.read_next_batch()
