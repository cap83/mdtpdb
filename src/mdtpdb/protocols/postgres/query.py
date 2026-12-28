# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Shared pre-parsed PostgreSQL query for frontend classification."""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from mdtpdb.protocols.postgres.text import strip_sql_comments
from mdtpdb.sql.dialect import MdtpDuckDB


@dataclass(frozen=True)
class ParsedPgQuery:
    """One PostgreSQL statement, normalized and parsed exactly once.

    ``text`` is the lightweight comment-free form used by PG's command
    detectors. ``expression`` is the SQLGlot AST used by catalog/CTAS/query
    classification. The raw statement is retained for execution and for
    callbacks that still need the original text.
    """

    raw: str
    text: str
    expression: exp.Expression | None
    parse_error: Exception | None = None

    @property
    def lowered(self) -> str:
        return self.text.lower()

    @property
    def is_comment_only(self) -> bool:
        return not self.text


def prepare_pg_query(sql: str) -> ParsedPgQuery:
    """Strip comments once and parse the statement once for all PG branches."""

    text = strip_sql_comments(sql).strip()
    if not text:
        return ParsedPgQuery(raw=sql, text="", expression=None)
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception as exc:
        return ParsedPgQuery(
            raw=sql,
            text=text,
            expression=None,
            parse_error=exc,
        )
    return ParsedPgQuery(raw=sql, text=text, expression=expression)
