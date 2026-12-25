"""pguint-compatible type names map to DuckDB unsigned storage."""

from __future__ import annotations

from mdtpdb.catalog.api.commands import parse_command, parse_create_table_as


def test_pguint_names_rewrite_to_duckdb_types():
    command = parse_command(
        "CREATE TABLE public.t (a uint1, b uint2, c uint4, d uint8, "
        "e mdp.uint4[], f _uint8)"
    )
    assert command.columns_sql == (
        "a UTINYINT, b USMALLINT, c UINTEGER, d UBIGINT, "
        "e UINTEGER[], f UBIGINT[]"
    )


def test_pguint_casts_keep_array_shape():
    command = parse_create_table_as(
        "CREATE TABLE public.t AS SELECT CAST('1' AS uint4) AS u, "
        "['x']::uint8[] AS us"
    )
    assert "UINTEGER" in command.select_sql
    assert "UBIGINT[]" in command.select_sql
