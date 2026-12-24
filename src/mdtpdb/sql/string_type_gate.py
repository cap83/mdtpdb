# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Reject length-qualified and fixed-length string type syntax.

MDTPDB has one string type: unbounded UTF-8 VARCHAR (PG text).  DuckDB accepts
VARCHAR(n), CHAR(n), BPCHAR and NCHAR but discards the length/padding metadata.
Doing the same to a user would silently change the requested type, so the SQL
frontends reject those forms before DuckDB normalizes them.
"""

from __future__ import annotations

from sqlglot.tokens import TokenType

from mdtpdb.sql.dialect import MdtpDuckDB


class StringTypeGateError(ValueError):
    """A bounded/fixed-length string type was requested."""


_STRING_TYPE_WORDS = {
    "VARCHAR",
    "CHAR",
    "CHARACTER",
    "BPCHAR",
    "NCHAR",
    "CHARACTER VARYING",
}
_BOUNDED_CHAR_WORDS = {"CHAR", "CHARACTER", "BPCHAR", "NCHAR"}
_IDENTIFIER_TOKENS = {TokenType.VAR, TokenType.IDENTIFIER, TokenType.TEXT}


def validate_unbounded_string_types(sql: str, *, ddl: bool = False) -> None:
    """Reject string type forms that imply a length or CHAR padding.

    ``ddl=True`` enables bare CHAR-family detection in column definitions;
    outside DDL, CHAR is only rejected in CAST/``::`` type positions so a
    column or alias named ``char`` remains usable.
    """
    try:
        tokens = list(MdtpDuckDB().tokenizer().tokenize(sql))
    except Exception:
        # The SQL parser will report malformed input with its normal error.
        return

    paren_is_cast: list[bool] = []
    for index, token in enumerate(tokens):
        text = (token.text or "").upper()
        previous = tokens[index - 1] if index else None
        following = tokens[index + 1] if index + 1 < len(tokens) else None

        if token.token_type == TokenType.L_PAREN:
            paren_is_cast.append(
                previous is not None
                and (previous.text or "").upper() == "CAST"
            )
            continue
        if token.token_type == TokenType.R_PAREN:
            if paren_is_cast:
                paren_is_cast.pop()
            continue

        if (
            text in _STRING_TYPE_WORDS
            and following is not None
            and following.token_type == TokenType.L_PAREN
        ):
            raise StringTypeGateError(
                "string length modifiers are not supported; "
                "use unbounded VARCHAR"
            )

        if text not in _BOUNDED_CHAR_WORDS:
            continue

        if ddl and previous is not None and previous.token_type in _IDENTIFIER_TOKENS:
            raise StringTypeGateError(
                f"{text} is not supported; use unbounded VARCHAR"
            )

        if previous is not None and previous.token_type == TokenType.DCOLON:
            raise StringTypeGateError(
                f"{text} is not supported; use unbounded VARCHAR"
            )
        if (
            previous is not None
            and previous.token_type == TokenType.ALIAS
            and paren_is_cast
            and paren_is_cast[-1]
        ):
            raise StringTypeGateError(
                f"{text} is not supported; use unbounded VARCHAR"
            )
