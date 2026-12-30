# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Allowlisted DuckDB settings that MDTPDB exposes per session.

The SQL surface is ``SELECT mdp_set_setting(name, value)``.  Most values are
passed as SQL string literals to DuckDB's SET command; DuckDB validates the
value and the session worker stores the normalized current value so it can be
reapplied after a worker restart.  A small set of MDTPDB-owned boolean options
is stored in DuckDB session variables instead (currently
``is_duckdb_explain``).
"""

from __future__ import annotations

import re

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
    "explain_output": "explain_output",
    "is_duckdb_explain": "is_duckdb_explain",
}

CUSTOM_SESSION_SETTING_DEFAULTS = {"is_duckdb_explain": "false"}
CUSTOM_SESSION_SETTINGS = frozenset(CUSTOM_SESSION_SETTING_DEFAULTS)

SUPPORTED_SESSION_SETTINGS = tuple(sorted(set(_ALLOWED.values())))

_TRUE_SETTING_VALUES = frozenset({"true", "1", "on", "yes"})
_FALSE_SETTING_VALUES = frozenset({"false", "0", "off", "no"})


def _boolean_session_setting(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if not isinstance(value, str):
        raise SessionSettingError(
            "session setting 'is_duckdb_explain' must be true or false"
        )
    normalized = value.strip().lower()
    if normalized in _TRUE_SETTING_VALUES:
        return True
    if normalized in _FALSE_SETTING_VALUES:
        return False
    raise SessionSettingError(
        "session setting 'is_duckdb_explain' must be true or false"
    )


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
    if canonical in CUSTOM_SESSION_SETTINGS:
        enabled = _boolean_session_setting(value)
        return (
            f"SET VARIABLE {canonical} = "
            f"{'true' if enabled else 'false'}"
        )
    if not isinstance(value, str):
        raise SessionSettingError("session setting value must be a string")
    return (
        f"SET {canonical} = {quote_string_literal(value)}"
    )


def session_setting_read_sql(name: str) -> str:
    """Return SQL that reads one allowlisted session setting."""
    canonical = canonical_session_setting(name)
    if canonical in CUSTOM_SESSION_SETTINGS:
        return (
            "SELECT getvariable("
            + quote_string_literal(canonical)
            + ")"
        )
    return (
        "SELECT current_setting("
        + quote_string_literal(canonical)
        + ")"
    )


def session_setting_reply_value(name: str, value: object) -> str | None:
    """Normalize a raw settings value for the session-setting APIs."""
    canonical = canonical_session_setting(name)
    if canonical in CUSTOM_SESSION_SETTINGS:
        if value is None:
            return "false"
        return "true" if _boolean_session_setting(value) else "false"
    return None if value is None else str(value)


_PRAGMA_VALUE = (
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[^\s;)]+"
)
_PRAGMA_SET = re.compile(
    r"^\s*pragma\s+(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"
    r"(?P<value>" + _PRAGMA_VALUE + r")\s*;?\s*$",
    re.IGNORECASE,
)
_PRAGMA_CALL = re.compile(
    r"^\s*pragma\s+(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)\s*\(\s*"
    r"(?P<value>" + _PRAGMA_VALUE + r")\s*\)\s*;?\s*$",
    re.IGNORECASE,
)


def _unquote_setting_literal(value: str) -> str:
    value = value.strip()
    if (
        len(value) >= 2
        and value[0] == value[-1]
        and value[0] in ("'", '"')
    ):
        quote = value[0]
        value = value[1:-1]
        if quote == "'":
            value = value.replace("''", "'")
        else:
            value = value.replace('""', '"')
    return value


def parse_pragma_session_setting(sql: str) -> tuple[str, str] | None:
    """Return (canonical name, value) for an allowlisted PRAGMA setter.

    PRAGMA statements for settings outside the session allowlist continue to
    be passed to DuckDB unchanged and are not remembered.
    """
    text = sql.strip()
    match = _PRAGMA_SET.match(text)
    if match is None:
        match = _PRAGMA_CALL.match(text)
    if match is None:
        return None
    try:
        canonical = canonical_session_setting(match.group("name"))
    except SessionSettingError:
        return None
    value = _unquote_setting_literal(match.group("value"))
    return canonical, value
