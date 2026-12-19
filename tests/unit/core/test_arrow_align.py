from decimal import Decimal

import pyarrow as pa

from mdtpdb.runtime.arrow_align import (
    aligned_reader,
    aligned_stream_reader,
    align_batch,
)


def _assert_aligned(batch, width: int):
    for index in range(batch.num_columns):
        # Buffer 0 is the validity bitmap. It is a byte-oriented bitmap and
        # is not required to be width-aligned; only the data buffer is.
        for buffer in batch.column(index).buffers()[1:]:
            if buffer is not None:
                assert buffer.address % width == 0


def test_decimal_buffer_is_aligned():
    value = Decimal("12345678901234567890")
    table = pa.table({"total": pa.array([value], pa.decimal128(38, 0))})

    batch = next(iter(aligned_reader(table)))

    assert batch.column(0).to_pylist() == [value]
    _assert_aligned(batch, 16)


def test_nullable_decimal_is_aligned():
    values = [Decimal("1"), None, Decimal("3")]
    table = pa.table({"v": pa.array(values, pa.decimal128(38, 0))})

    batch = next(iter(aligned_reader(table)))

    assert batch.column(0).to_pylist() == values
    assert batch.column(0).null_count == 1
    _assert_aligned(batch, 16)


def test_plain_columns_are_untouched():
    table = pa.table({"id": [1, 2], "name": ["a", "b"]})

    batch = next(iter(aligned_reader(table)))

    assert batch.to_pydict() == {"id": [1, 2], "name": ["a", "b"]}


def test_align_batch_without_wide_types_returns_same_batch():
    batch = pa.table({"id": [1]}).to_batches()[0]

    assert align_batch(batch) is batch


def test_aligned_reader_keeps_schema_for_empty_table():
    table = pa.table({"x": pa.array([], pa.int32())})

    batches = list(aligned_reader(table))

    assert len(batches) == 1
    assert batches[0].num_rows == 0
    assert batches[0].schema.names == ["x"]


def test_aligned_stream_reader_is_lazy():
    schema = pa.schema([("x", pa.int64())])
    seen = []

    def batches():
        for value in (1, 2):
            seen.append(value)
            yield pa.record_batch({"x": [value]})

    reader = aligned_stream_reader(schema, batches())
    assert seen == []
    assert next(reader).column(0).to_pylist() == [1]
    assert seen == [1]
    assert next(reader).column(0).to_pylist() == [2]
    assert list(reader) == []
