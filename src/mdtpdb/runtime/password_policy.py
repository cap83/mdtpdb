# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Which statements are allowed before a first-login password change.

The bootstrap password flag is intentionally restrictive: while it is active,
DBeaver and psql may finish their handshake and read PostgreSQL/catalog
metadata, but they may not read user tables. The only data-changing statement
allowed is the self-service password change itself.
"""

import re

import sqlglot
from sqlglot import exp

from mdtpdb.sql.dialect import MdtpDuckDB


_SESSION_PREFIXES = (
    "set ",
    "show ",
    "reset ",
    "discard ",
    "begin",
    "start transaction",
    "commit",
    "rollback",
    "deallocate ",
)

_METADATA_NAMES = (
    "pg_settings",
    "pg_type",
    "pg_class",
    "pg_attribute",
    "pg_namespace",
    "pg_proc",
    "pg_database",
    "pg_roles",
    "pg_user",
    "pg_index",
    "pg_constraint",
    "pg_tables",
    "pg_views",
    "pg_matviews",
)


def _strip_comments(sql: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", text)


def before_password_change_allowed(
    sql: str,
    *,
    text: str | None = None,
    expression=None,
) -> bool:
    """True only for session setup and catalog metadata before ALTER USER."""
    text = (
        text if text is not None else _strip_comments(sql)
    ).strip().rstrip(";").strip().lower()
    if not text:
        return True
    if text.startswith("alter user"):
        return True
    if text.startswith(_SESSION_PREFIXES):
        return True
    if not text.startswith("select "):
        return False

    if expression is None:
        try:
            expression = sqlglot.parse_one(text, read=MdtpDuckDB)
        except Exception:
            return False

    for table in expression.find_all(exp.Table):
        name = (table.name or "").lower()
        db = table.args.get("db") or table.args.get("catalog")
        db_name = db.name.lower() if getattr(db, "name", None) else ""
        if db_name in ("pg_catalog", "information_schema"):
            continue
        if name in _METADATA_NAMES:
            continue
        table_sql = table.sql().lower()
        if "pg_catalog" in table_sql or "information_schema" in table_sql:
            continue
        return False
    return True
