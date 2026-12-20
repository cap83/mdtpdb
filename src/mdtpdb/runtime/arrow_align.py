# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Alignment of wide Arrow buffers for arrow-rs (riffq).

Arrow IPC lays buffers out at 8-byte boundaries, while arrow-rs requires
alignment by element size: decimal128 needs 16 bytes, decimal256 needs 32.
As a result, values like `sum(bigint)` (HUGEINT -> decimal128) crashed the
riffq worker with the panic "Memory pointer ... is not aligned".

`align_batch` copies such columns into dedicated pyarrow buffers (64-byte
aligned) with `offset = 0`.
"""

import numpy as np
import pyarrow as pa


def _is_wide(data_type) -> bool:
    if pa.types.is_decimal(data_type):
        return True
    if pa.types.is_fixed_size_binary(data_type):
        return data_type.byte_width >= 16
    return False


def _validity_bitmap(array: pa.Array):
    if array.null_count == 0:
        return None

    nulls = np.asarray(array.is_null())
    valid = (~nulls).astype(np.uint8)
    packed = np.packbits(valid, bitorder="little")

    return pa.py_buffer(packed.tobytes())


def _copy_wide(array: pa.Array) -> pa.Array:
    width = array.type.bit_width // 8
    data = array.buffers()[1]

    start = array.offset * width
    raw = data.slice(start, len(array) * width)

    destination = pa.allocate_buffer(len(array) * width)
    memoryview(destination)[:] = memoryview(raw)

    return pa.Array.from_buffers(
        array.type,
        len(array),
        [_validity_bitmap(array), destination],
        null_count=array.null_count,
        offset=0,
    )


def align_batch(batch: pa.RecordBatch) -> pa.RecordBatch:
    """Return a batch whose wide columns live in aligned buffers."""
    arrays = []
    changed = False

    for index in range(batch.num_columns):
        column = batch.column(index)

        if _is_wide(column.type):
            arrays.append(_copy_wide(column))
            changed = True
        else:
            arrays.append(column)

    if not changed:
        return batch

    return pa.RecordBatch.from_arrays(arrays, schema=batch.schema)


def aligned_stream_reader(
    schema: pa.Schema, batches
) -> pa.RecordBatchReader:
    """Align batches lazily, without serialising the whole result to IPC."""
    def aligned_batches():
        seen = False
        for batch in batches:
            seen = True
            yield align_batch(batch)
        if not seen and schema:
            yield pa.RecordBatch.from_arrays(
                [pa.array([], type=field.type) for field in schema],
                schema=schema,
            )

    return pa.RecordBatchReader.from_batches(schema, aligned_batches())


def aligned_reader(table: pa.Table) -> pa.RecordBatchReader:
    """IPC repacking (aligns all buffers) plus wide-type alignment."""
    sink = pa.BufferOutputStream()

    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)

    stream = pa.ipc.open_stream(sink.getvalue())
    batches = [align_batch(batch) for batch in stream]

    # An empty IPC stream carries a schema but no batches; riffq then loses
    # the schema (prepared statements send DataRow without RowDescription).
    # Send one zero-row batch so the schema survives.
    if not batches and table.schema:
        batches = [
            pa.RecordBatch.from_arrays(
                [
                    pa.array([], type=field.type)
                    for field in table.schema
                ],
                schema=table.schema,
            )
        ]

    return pa.RecordBatchReader.from_batches(table.schema, batches)
