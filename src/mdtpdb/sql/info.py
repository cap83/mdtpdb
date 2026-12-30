# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Protocol-neutral MDTP SQL info functions."""

from __future__ import annotations

import re

import duckdb

from mdtpdb import __version__
from mdtpdb.sql.rewrite import RewriteError

_INFO_SELECT = re.compile(
    r"^\s*select\s+(?P<items>.+?)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_INFO_ITEM = re.compile(
    r"^\s*(?P<name>mdp_(?:version|session_id|current_user|"
    r"current_database|current_schema|uptime_seconds|catalog_version|"
    r"refresh_metadata|is_superuser|duckdb_version)|pg_backend_pid)\s*\(\s*\)\s*"
    r"(?:as\s+(?P<alias>[a-z_][a-z0-9_$]*))?\s*$",
    re.IGNORECASE,
)


def parse_info_calls(sql: str) -> list[tuple[str, str | None]] | None:
    """Return info-function calls for a simple SELECT list.

    Supports both one function and several functions in one statement, for
    example ``SELECT mdp_version(), mdp_current_user()``. Only bare function
    calls with optional aliases are accepted; arbitrary SQL expressions are
    left to the normal worker path.
    """

    match = _INFO_SELECT.match(sql)
    if match is None:
        return None
    calls = []
    for item in match.group("items").split(","):
        item_match = _INFO_ITEM.match(item)
        if item_match is None:
            return None
        calls.append(
            (
                item_match.group("name").lower(),
                item_match.group("alias"),
            )
        )
    return calls or None


def parse_info_call(sql: str) -> tuple[str, str | None] | None:
    """Return ``(function_name, alias)`` for a single info-function select."""

    calls = parse_info_calls(sql)
    if calls is None or len(calls) != 1:
        return None
    return calls[0]


def info_value(
    server,
    name: str,
    *,
    user: str | None,
    database: str | None,
    schema: str | None,
    session_id: str | None,
):
    """Evaluate one MDTP SQL info function against the current session."""

    if name == "mdp_version":
        return __version__
    if name == "mdp_duckdb_version":
        return duckdb.__version__
    if name in ("mdp_session_id", "pg_backend_pid"):
        return session_id
    if name == "mdp_current_user":
        return user or ""
    if name == "mdp_current_database":
        return database or server.config.default_db_name
    if name == "mdp_current_schema":
        return schema or "public"
    if name == "mdp_uptime_seconds":
        return float(server.health()["uptime_seconds"])
    if name == "mdp_catalog_version":
        return int(server.metadata_store.version)
    if name == "mdp_refresh_metadata":
        if not server.is_superuser(user):
            raise RewriteError(
                "permission denied to refresh metadata",
                "42501",
            )
        server.refresh_metadata()
        return int(server.metadata_store.version)
    if name == "mdp_is_superuser":
        return bool(server.is_superuser(user))
    raise ValueError(f"unknown mdtpdb info function: {name}")
