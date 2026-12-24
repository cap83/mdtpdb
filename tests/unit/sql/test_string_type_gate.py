# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""The product string type is unbounded VARCHAR; reject bounded forms."""

from __future__ import annotations

import pytest

from mdtpdb.sql.string_type_gate import (
    StringTypeGateError,
    validate_unbounded_string_types,
)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'x'::VARCHAR",
        "SELECT 'x'::TEXT",
        "SELECT 'x'::STRING",
        "SELECT [1, 2]::INTEGER[]",
        "SELECT char FROM public.t",
        "SELECT 1 AS char",
        "SELECT CAST(x AS TEXT)",
        "CREATE TABLE t (v VARCHAR, c VARCHAR)",
        "CREATE TABLE t (char INT)",
        "CREATE TABLE t (v CHARACTER VARYING)",
    ],
)
def test_unbounded_string_forms_are_allowed(sql):
    validate_unbounded_string_types(
        sql,
        ddl=sql.lstrip().upper().startswith("CREATE TABLE"),
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'x'::VARCHAR(10)",
        "SELECT 'x'::CHAR(5)",
        "SELECT x::CHAR",
        "SELECT CAST(x AS CHAR)",
        "SELECT CAST(x AS BPCHAR)",
        "SELECT CAST(x AS NCHAR)",
        "SELECT CAST(x AS CHARACTER VARYING(5))",
        "CREATE TABLE t (v VARCHAR(10))",
        "CREATE TABLE t (v CHAR)",
        "CREATE TABLE t (v BPCHAR)",
        "CREATE TABLE t (v NCHAR)",
    ],
)
def test_bounded_string_forms_are_rejected(sql):
    with pytest.raises(StringTypeGateError):
        validate_unbounded_string_types(
            sql,
            ddl=sql.lstrip().upper().startswith("CREATE TABLE"),
        )
