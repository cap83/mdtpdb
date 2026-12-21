# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small SQL/name text helpers shared by catalog and protocol code."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

T = TypeVar("T")


def lookup_name(mapping: Mapping[str, T], name: str) -> T | None:
    """Name lookup: exact match first, then case-insensitive."""
    if name in mapping:
        return mapping[name]

    lowered = name.lower()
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
