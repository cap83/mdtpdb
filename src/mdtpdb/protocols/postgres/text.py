# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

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


_SQLSTATE_PREFIX = re.compile(r"^([0-9A-Z]{5}):\s*(.*)$", re.DOTALL)


def first_line(exc: Exception) -> str:
    text = str(exc).strip()

    # Flight appends ". Detail: Python exception: <traceback>" to the error.
    text = text.split(" Detail:", 1)[0]

    return text.splitlines()[0][:500]


def split_sqlstate(message: str) -> tuple[str, str]:
    """A worker message looks like `42P01: relation ...`."""
    match = _SQLSTATE_PREFIX.match(message)
    if match:
        return match.group(1), match.group(2)
    return "XX000", message


def redact_sql(sql: str) -> str:
    """Do not write passwords from user-management SQL to logs."""
    return re.sub(
        r"""(?is)(password\s+)(?:'(?:''|[^'])*'|"[^"]*"|\S+)""",
        r"\1'***'",
        sql,
    )
