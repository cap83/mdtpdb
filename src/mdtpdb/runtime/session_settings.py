# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Allowlisted DuckDB settings that MDTPDB exposes per session.

The SQL surface is ``SELECT mdp_set_setting(name, value)``.  Values are always
passed as SQL string literals to DuckDB's SET command; DuckDB validates the
value and the session worker stores the normalized current value so it can be
reapplied after a worker restart.
"""

from __future__ import annotations

from mdtpdb.sql.text import quote_string_literal


class SessionSettingError(ValueError):
    """A setting is not part of MDTPDB's safe session-settings allowlist."""


_ALLOWED = {
    "timezone": "TimeZone",
    "time_zone": "TimeZone",
    "calendar": "Calendar",
    "default_collation": "default_collation",
    "default_null_order": "default_null_order",
    "default_order": "default_order",
    "preserve_insertion_order": "preserve_insertion_order",
    "integer_division": "integer_division",
    "ieee_floating_point_ops": "ieee_floating_point_ops",
    "binary_as_string": "binary_as_string",
    "old_implicit_casting": "old_implicit_casting",
}

SUPPORTED_SESSION_SETTINGS = tuple(sorted(set(_ALLOWED.values())))


def canonical_session_setting(name: object) -> str:
    if not isinstance(name, str):
        raise SessionSettingError("session setting name must be a string")
    key = name.strip().lower()
    canonical = _ALLOWED.get(key)
    if canonical is None:
        raise SessionSettingError(
            f"session setting '{name}' is not supported; allowed settings: "
            + ", ".join(SUPPORTED_SESSION_SETTINGS)
        )
    return canonical


def session_setting_sql(name: str, value: object) -> str:
    canonical = canonical_session_setting(name)
    if not isinstance(value, str):
        raise SessionSettingError("session setting value must be a string")
    return (
        f"SET {canonical} = {quote_string_literal(value)}"
    )
