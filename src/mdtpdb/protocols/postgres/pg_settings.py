# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL pg_settings compatibility.

DBeaver/JDBC issue several shapes of:

    SELECT ... FROM pg_settings WHERE name = ...

DataFusion exposes pg_settings, but unqualified lookups can fall through to
the host as public.pg_settings. Execute settings queries against a small
in-memory table instead, so filters, projections and joins to pg_settings
keep their normal SQL semantics.
"""

from __future__ import annotations

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.sql.dialect import MdtpDuckDB

SETTINGS_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("setting", pa.string()),
        ("unit", pa.string()),
        ("category", pa.string()),
        ("short_desc", pa.string()),
        ("extra_desc", pa.string()),
        ("context", pa.string()),
        ("vartype", pa.string()),
        ("source", pa.string()),
        ("min_val", pa.string()),
        ("max_val", pa.string()),
        ("enumvals", pa.list_(pa.string())),
        ("boot_val", pa.string()),
        ("reset_val", pa.string()),
        ("sourcefile", pa.string()),
        ("sourceline", pa.int32()),
        ("pending_restart", pa.bool_()),
    ]
)

_DEFAULT = "default"

# Values that clients commonly ask for.  This is deliberately a compatibility
# surface, not a complete PostgreSQL GUC catalogue.
_SETTINGS = [
    ("application_name", "", "Client Connection Defaults / Statement Behavior"),
    ("client_encoding", "UTF8", "Client Connection Defaults / Locale and Formatting"),
    ("DateStyle", "ISO, YMD", "Client Connection Defaults / Locale and Formatting"),
    ("default_transaction_isolation", "read committed", "Client Connection Defaults / Transaction"),
    ("extra_float_digits", "1", "Client Connection Defaults / Locale and Formatting"),
    ("search_path", "public", "Client Connection Defaults / Statement Behavior"),
    ("server_encoding", "UTF8", "Client Connection Defaults / Locale and Formatting"),
    ("server_version", "16.0", "Preset Options"),
    ("standard_conforming_strings", "on", "Version and Platform Compatibility"),
    ("TimeZone", "UTC", "Client Connection Defaults / Locale and Formatting"),
]


def settings_table() -> pa.Table:
    rows = [
        {
            "name": name,
            "setting": value,
            "unit": None,
            "category": category,
            "short_desc": None,
            "extra_desc": None,
            "context": "user",
            "vartype": "string",
            "source": _DEFAULT,
            "min_val": None,
            "max_val": None,
            "enumvals": None,
            "boot_val": value,
            "reset_val": value,
            "sourcefile": None,
            "sourceline": None,
            "pending_restart": False,
        }
        for name, value, category in _SETTINGS
    ]
    return pa.Table.from_pylist(rows, schema=SETTINGS_SCHEMA)


def _settings_only_expression(sql: str, *, expression=None):
    """Return a parsed SELECT if every referenced table is pg_settings."""
    if expression is None:
        try:
            expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
        except Exception:
            return None
    if not isinstance(expression, exp.Select):
        return None
    tables = list(expression.find_all(exp.Table))
    if not tables:
        return None
    for table in tables:
        name = (table.name or "").lower()
        database = table.args.get("db")
        database = (database.name if database is not None else "").lower()
        if name != "pg_settings" or database not in ("", "pg_catalog"):
            return None
    return expression


def settings_query(sql: str, *, expression=None) -> pa.Table | None:
    """Execute a catalog-only pg_settings query, or return None."""
    expression = _settings_only_expression(
        sql,
        expression=expression,
    )
    if expression is None:
        return None
    # The rewrite below mutates the AST. Keep the shared query expression
    # untouched for the remaining PG classifiers.
    expression = expression.copy()

    for table in expression.find_all(exp.Table):
        table.set("this", exp.to_identifier("__mdtpdb_pg_settings"))
        table.set("db", None)
        table.set("catalog", None)

    rendered = expression.sql(dialect=MdtpDuckDB)
    connection = duckdb.connect(":memory:")
    try:
        connection.register("__mdtpdb_pg_settings", settings_table())
        return connection.execute(rendered).to_arrow_table()
    finally:
        connection.close()
