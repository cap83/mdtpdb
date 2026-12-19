from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.runtime.resources import ResourceRequest
from mdtpdb.runtime.rpc_codec import decode_value, encode_value


def test_rpc_codec_round_trips_supported_values():
    value = {
        "path": Path("data/main"),
        "when": datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc),
        "set": {"a", "b"},
        "request": ResourceRequest(
            memory_bytes=1024,
            threads=2,
            clear_memory=True,
        ),
        "table": pa.table({"id": [1, 2]}),
        "schema": pa.schema([("id", pa.int64())]),
        "bytes": b"\x00\x01raw",
        "metadata": Metadata(name="catalog"),
    }

    decoded = decode_value(encode_value(value))

    assert decoded["path"] == Path("data/main")
    assert decoded["when"] == value["when"]
    assert decoded["set"] == {"a", "b"}
    assert decoded["request"].memory_bytes == 1024
    assert decoded["request"].threads == 2
    assert decoded["request"].clear_memory is True
    assert decoded["table"].to_pydict() == {"id": [1, 2]}
    assert decoded["schema"].equals(value["schema"])
    assert decoded["bytes"] == b"\x00\x01raw"
    assert decoded["metadata"].name == "catalog"
