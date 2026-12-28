# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small SQL/name text helpers shared by catalog and protocol code."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

T = TypeVar("T")


def folded_name_map(mapping: Mapping[str, T]) -> dict[str, T]:
    """Build a case-insensitive lookup map, preserving first match order."""
    folded: dict[str, T] = {}
    for key, value in mapping.items():
        folded.setdefault(str(key).lower(), value)
    return folded


def lookup_name(
    mapping: Mapping[str, T],
    name: str,
    *,
    folded: Mapping[str, T] | None = None,
) -> T | None:
    """Name lookup: exact match first, then case-insensitive.

    Callers that resolve many names against the same stable mapping can pass a
    precomputed ``folded`` map (see :func:`folded_name_map`) to avoid a linear
    scan on every case-insensitive lookup.
    """
    if name in mapping:
        return mapping[name]

    lowered = name.lower()
    if folded is not None:
        return folded.get(lowered)
    for key, value in mapping.items():
        if key.lower() == lowered:
            return value
    return None


def quote_string_literal(value: object) -> str:
    """Render a value as a single-quoted DuckDB SQL string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def quote_identifier(value: object) -> str:
    """Render a DuckDB identifier using double quotes."""
    return '"' + str(value).replace('"', '""') + '"'


def strip_leading_comments(text: str) -> str:
    """Ignore leading SQL comments such as the query comment dbt injects."""
    while True:
        text = text.lstrip()
        if text.startswith("/*"):
            end = text.find("*/", 2)
            if end < 0:
                return text
            text = text[end + 2 :]
            continue
        if text.startswith("--"):
            end = text.find("\n")
            if end < 0:
                return ""
            text = text[end + 1 :]
            continue
        return text
