"""Small PostgreSQL-frontend text/Arrow helpers."""

from __future__ import annotations

import re

import pyarrow as pa


def strip_sql_comments(sql: str) -> str:
    """Remove comments for lightweight command detection only."""
    text = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", text)


def empty_reader() -> pa.RecordBatchReader:
    schema = pa.schema([])
    batch = pa.RecordBatch.from_arrays([], schema=schema)
    return pa.RecordBatchReader.from_batches(schema, [batch])
