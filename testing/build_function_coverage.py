"""Build the DuckDB function/operator coverage manifest for SQL regression.

The source of truth is ``duckdb_functions()`` in the DuckDB version pinned by
MDTPDB, not a hand-written web-page scrape. The generated manifest contains:

* every function overload (name/type/parameters) and its policy classification;
* executable ``LIMIT 0`` smoke statements for simple scalar/aggregate
  signatures, pre-validated in a local DuckDB connection;
* the list of blocked file/dynamic-SQL functions.

Run:
    .venv/Scripts/python.exe testing/build_function_coverage.py
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from mdtpdb.sql.rewrite import FORBIDDEN_FUNCTIONS


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "integration_sql" / "coverage" / "duckdb_functions.json"

# Types for which a typed NULL is enough to validate resolution/planning. More
# exotic types are kept in the inventory but get no automatic smoke call.
UNSUPPORTED_RETURN_TYPES = {"TYPE", "VARIANT", "GEOMETRY", "UNION"}

SAFE_TYPES = {
    "BOOL",
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "FLOAT",
    "DOUBLE",
    "VARCHAR",
    "DATE",
    "TIME",
    "TIMESTAMP",
    "TIMESTAMP WITH TIME ZONE",
    "INTERVAL",
    "UUID",
    "JSON",
    "BLOB",
}


def safe_type(value: str) -> bool:
    value = value.strip()
    if value in SAFE_TYPES:
        return True
    if value.endswith("[]"):
        return safe_type(value[:-2])
    if value.startswith("DECIMAL(") and value.endswith(")"):
        return True
    return False


def build() -> dict:
    con = duckdb.connect()
    version = con.execute("select version()").fetchone()[0]
    rows = con.execute(
        "select function_name, function_type, parameters, parameter_types, "
        "return_type, has_side_effects, alias_of from duckdb_functions() "
        "order by function_name, function_type, parameters"
    ).fetchall()

    signatures = []
    cases = []
    seen_cases = set()

    for name, kind, params, types, return_type, side_effects, alias_of in rows:
        blocked = name in FORBIDDEN_FUNCTIONS
        signatures.append(
            {
                "name": name,
                "type": kind,
                "parameters": list(params or []),
                "parameter_types": list(types or []),
                "blocked": blocked,
                "alias_of": alias_of,
                "side_effects": bool(side_effects),
            }
        )

        if blocked or side_effects or alias_of:
            continue
        if (return_type or "").upper() in UNSUPPORTED_RETURN_TYPES:
            continue
        if kind not in ("scalar", "aggregate"):
            continue
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue
        if not types or len(types) > 3 or not all(safe_type(t) for t in types):
            continue

        args = ", ".join(f"NULL::{t}" for t in types)
        if kind == "scalar":
            sql = f"SELECT {name}({args}) LIMIT 0"
        else:
            sql = f"SELECT {name}({args}) FROM (SELECT 1) LIMIT 0"
        if sql in seen_cases:
            continue

        # Only keep signatures that DuckDB itself can resolve. This removes
        # overloads that need a non-NULL argument/type coercion at bind time.
        try:
            con.execute(sql).fetchall()
        except Exception:
            continue

        seen_cases.add(sql)
        cases.append(
            {
                "function": name,
                "type": kind,
                "sql": sql,
            }
        )

    blocked_names = sorted(
        {
            row[0]
            for row in rows
            if row[0] in FORBIDDEN_FUNCTIONS
        }
    )
    return {
        "duckdb_version": version,
        "generated_at": datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat(),
        "source": "duckdb_functions()",
        "total_rows": len(rows),
        "unique_names": len({row[0] for row in rows}),
        "blocked": blocked_names,
        "signatures": signatures,
        "smoke_cases": cases,
    }


def main() -> None:
    manifest = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(
        f"wrote {OUT}: {manifest['total_rows']} overloads, "
        f"{len(manifest['smoke_cases'])} smoke cases, "
        f"{len(manifest['blocked'])} blocked names"
    )


if __name__ == "__main__":
    main()
