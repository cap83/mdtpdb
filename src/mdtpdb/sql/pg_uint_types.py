# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Translate pguint-compatible PostgreSQL type names to DuckDB storage types."""

from __future__ import annotations

import sqlglot
from sqlglot import exp

from mdtpdb.catalog.pg_uint_types import PG_UINT_DDL_ALIASES
from mdtpdb.catalog.system_types import SYSTEM_TYPE_ALIASES
from mdtpdb.sql.dialect import MdtpDuckDB


def rewrite_pg_uint_type_aliases(expression: exp.Expression) -> None:
    """Replace ``uint1``..``uint8`` type references with DuckDB unsigned types."""

    for data_type in list(expression.find_all(exp.DataType)):
        if data_type.this != exp.DataType.Type.USERDEFINED:
            continue
        kind = data_type.args.get("kind")
        name = getattr(kind, "name", None)
        if not name and kind is not None:
            name = str(kind)
        if not name:
            continue
        leaf = name.rsplit(".", 1)[-1].strip('"').lower()
        target = PG_UINT_DDL_ALIASES.get(leaf)
        if target is None:
            target = SYSTEM_TYPE_ALIASES.get(leaf)
        if target is None:
            continue
        replacement = sqlglot.parse_one(
            f"CAST(NULL AS {target})",
            read=MdtpDuckDB,
        ).args.get("to")
        if replacement is not None:
            data_type.replace(replacement)
