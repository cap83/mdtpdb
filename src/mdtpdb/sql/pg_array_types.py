# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL internal array type names accepted in DDL.

PostgreSQL names array types with an underscore prefix (``_int4`` is the
array type of ``int4``).  DBeaver's PostgreSQL DDL generator emits those
internal names: ``bools _bool``, ``ints _int4``.  They are valid PostgreSQL
syntax, so MDTPDB should accept them as aliases for its array types instead of
asking DuckDB to resolve a type named ``_int4``.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

from mdtpdb.sql.dialect import MdtpDuckDB

POSTGRES_ARRAY_TYPE_ALIASES: dict[str, str] = {
    "_bool": "BOOLEAN[]",
    "_int2": "SMALLINT[]",
    "_int4": "INTEGER[]",
    "_int8": "BIGINT[]",
    "_float4": "FLOAT[]",
    "_float8": "DOUBLE[]",
    "_numeric": "DECIMAL[]",
    "_text": "TEXT[]",
    "_varchar": "VARCHAR[]",
    "_bytea": "BLOB[]",
    "_date": "DATE[]",
    "_time": "TIME[]",
    "_timestamp": "TIMESTAMP[]",
    "_timestamptz": "TIMESTAMPTZ[]",
    "_uuid": "UUID[]",
    "_json": "JSON[]",
}


def rewrite_postgres_array_type_aliases(expression: exp.Expression) -> None:
    """Replace ``_int4``-style type names in an AST with array types."""

    for data_type in list(expression.find_all(exp.DataType)):
        if data_type.this != exp.DataType.Type.USERDEFINED:
            continue
        kind = data_type.args.get("kind")
        name = getattr(kind, "name", None)
        if not name and kind is not None:
            name = str(kind)
        target = POSTGRES_ARRAY_TYPE_ALIASES.get((name or "").lower())
        if target is None:
            # PostgreSQL names the array type of a user-defined type with an
            # underscore prefix (`_mood` is `mood[]`). DBeaver emits that
            # internal spelling in generated table DDL; map it to the array
            # type so the catalog enum type can be resolved normally.
            parts = name.rsplit(".", 1) if name else []
            leaf = parts[-1] if parts else ""
            if leaf.startswith("_"):
                if len(parts) == 2:
                    target = f"{parts[0]}.{leaf[1:]}[]"
                else:
                    target = f"{leaf[1:]}[]"
            else:
                continue
        replacement = sqlglot.parse_one(
            f"CAST(NULL AS {target})",
            read=MdtpDuckDB,
        ).args.get("to")
        if replacement is None:
            continue
        data_type.replace(replacement)
