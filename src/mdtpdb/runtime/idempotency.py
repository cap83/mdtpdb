# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Idempotency helpers for durable request ids."""

from __future__ import annotations

import hashlib
import re

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")

_SQL_HINT_RE = re.compile(
    r"^\s*(?:"
    r"/(?P<star>\*)\s*mdtpdb_request_id\s*=\s*(?P<block>[A-Za-z0-9_.:-]+)\s*\*\/"
    r"|--[ \t]*mdtpdb_request_id\s*=\s*(?P<line>[A-Za-z0-9_.:-]+)[^\n]*\n?"
    r")",
    re.IGNORECASE,
)


def normalize_request_id(value) -> str | None:
    """Validate an optional client request id and return it unchanged."""
    if value is None:
        return None
    if not isinstance(value, str) or not _REQUEST_ID_RE.match(value):
        raise ValueError(
            "request_id must be 1-200 characters of letters, digits, "
            "underscore, dot, colon or hyphen"
        )
    return value


def operation_token(request_id: str) -> str:
    """Stable filesystem-safe token derived from a request id."""
    return hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:24]


def extract_request_id(sql: str) -> tuple[str, str | None]:
    """Remove a leading request-id hint from SQL and return its value."""
    match = _SQL_HINT_RE.match(sql)
    if match is None:
        return sql, None
    request_id = match.group("block") or match.group("line")
    return sql[match.end() :], request_id
