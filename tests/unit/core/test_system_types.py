"""Extended system type aliases and storage expressions."""

from __future__ import annotations

import pyarrow as pa

from mdtpdb.catalog.api.commands import parse_command
from mdtpdb.catalog.system_types import (
    extended_array_info,
    flight_extension_name,
    system_type_for_duckdb,
    system_type_field_markers,
)
from mdtpdb.storage.type_codecs import (
    is_text_storage,
    prepare_type_input,
    read_cast_expression,
    result_array_expression,
    storage_export_expression,
    storage_kind,
)
from mdtpdb.protocols.postgres.handlers.introspection import _pg_type_oid


def test_system_type_aliases_rewrite_to_native_types():
    command = parse_command(
        "CREATE TABLE public.t (a mdp.uint16, b mdp.bignum, "
        "c mdp.varint, d mdp.time_ns, e mdp.timestamp_ns, "
        "f mdp.geometry, g mdp.variant)"
    )
    assert command.columns_sql == (
        "a UINT128, b BIGNUM, c BIGNUM, d TIME_NS, "
        "e TIMESTAMP_NS, f GEOMETRY, g VARIANT"
    )


def test_system_types_are_detected_and_annotated():
    assert system_type_for_duckdb("UHUGEINT").oid == 1_900_000_011
    assert system_type_for_duckdb("BIGNUM").pg_name == "bignum"
    assert system_type_for_duckdb("UNION(i INTEGER, v VARCHAR)").pg_name == "union"
    assert system_type_for_duckdb("GEOMETRY('OGC:CRS84')").pg_name == "geometry"
    assert system_type_for_duckdb("VARIANT").pg_name == "variant"
    assert system_type_for_duckdb("TIMESTAMPTZ_NS").pg_name == "timestamptz_ns"
    assert flight_extension_name("UHUGEINT") == b"mdtpdb.uint16"
    assert flight_extension_name("VARIANT") == b"mdtpdb.variant"
    markers = system_type_field_markers(
        [("x", "UHUGEINT"), ("y", "BIGNUM"), ("z", "TIME_NS")]
    )
    assert int(markers[0][b"mdtpdb.pg_type_oid"]) == 1_900_000_011
    assert markers[1][b"mdtpdb.pg_type_name"] == b"bignum"
    assert markers[2][b"mdtpdb.pg_type_name"] == b"time_ns"


def test_table_attribute_oids_for_extended_types():
    assert _pg_type_oid("UHUGEINT") == 1_900_000_011
    assert _pg_type_oid("UNION(i INTEGER, v VARCHAR)") == 1_900_000_019
    assert _pg_type_oid("GEOMETRY('OGC:CRS84')") == 1_900_000_021
    assert _pg_type_oid("VARIANT") == 1_900_000_023
    assert _pg_type_oid("TIME WITH TIME ZONE") == 1266
    assert _pg_type_oid("TIMESTAMP WITH TIME ZONE") == 1184
    assert _pg_type_oid("TIMESTAMP_S") == 1114
    assert _pg_type_oid("TIME_NS") == 1_900_000_013
    assert _pg_type_oid("TIMESTAMP_NS") == 1_900_000_015
    assert _pg_type_oid("TIMESTAMPTZ_NS") == 1_900_000_025


def test_storage_and_read_expressions_for_extended_types():
    assert storage_kind("HUGEINT") == "text"
    assert storage_kind("UHUGEINT") == "text"
    assert storage_kind("UNION(i INTEGER, v VARCHAR)") == "json"
    assert storage_kind("GEOMETRY") == "text"
    assert is_text_storage("TIMESTAMP_NS")
    assert read_cast_expression("u", "UNION(i INTEGER, v VARCHAR)") == (
        'CAST(CAST("u" AS JSON) AS UNION(i INTEGER, v VARCHAR))'
    )
    assert read_cast_expression("h", "HUGEINT") == 'CAST("h" AS HUGEINT)'


def test_prepare_type_input_converts_to_storage_text():
    source = pa.table(
        {
            "u": ["340282366920938463463374607431768211455"],
            "h": ["170141183460469231731687303715884105727"],
            "n": ["12:34:56.123456789"],
        }
    )
    result = prepare_type_input(
        source,
        ["UHUGEINT", "HUGEINT", "TIME_NS"],
    )
    assert result.schema.field("u").type == pa.string()
    assert result.schema.field("h").type == pa.string()
    assert result.schema.field("n").type == pa.string()
    assert result.column("u").to_pylist() == [
        "340282366920938463463374607431768211455"
    ]


def test_extended_array_codec_expressions():
    assert extended_array_info("UHUGEINT[]")[0] == "UHUGEINT"
    assert extended_array_info("UNION(i INTEGER, v VARCHAR)[]")[0].startswith(
        "UNION("
    )
    assert extended_array_info("TIMETZ[]")[0] == "TIMETZ"
    assert extended_array_info("INTEGER[]") is None
    assert storage_kind("UHUGEINT[]") == "text"
    assert storage_kind("UNION(i INTEGER, v VARCHAR)[]") == "json"
    assert storage_export_expression("u", "UHUGEINT[]") == (
        'CAST("u" AS VARCHAR)'
    )
    assert storage_export_expression(
        "u", "UNION(i INTEGER, v VARCHAR)[]"
    ) == 'to_json("u")'
    assert read_cast_expression("u", "UHUGEINT[]") == (
        'CAST("u" AS UHUGEINT[])'
    )
    assert read_cast_expression(
        "u", "UNION(i INTEGER, v VARCHAR)[]"
    ) == 'CAST(CAST("u" AS JSON) AS UNION(i INTEGER, v VARCHAR)[])'
    assert result_array_expression("u", "UHUGEINT[]") == (
        'list_transform("u", lambda x1: CAST(x1 AS VARCHAR))'
    )
    assert result_array_expression(
        "u", "UNION(i INTEGER, v VARCHAR)[]"
    ) == 'list_transform("u", lambda x1: to_json(x1))'


def test_prepare_type_input_converts_union_array_to_json_text():
    source = pa.table(
        {"u": pa.array([['{"i":7}']], type=pa.list_(pa.string()))}
    )
    result = prepare_type_input(
        source, ["UNION(i INTEGER, v VARCHAR)[]"]
    )
    assert result.schema.field("u").type == pa.string()
    assert result.column("u").to_pylist() == ['[{"i":7}]']


def test_prepare_type_input_keeps_native_types_untouched():
    source = pa.table({"id": [1, 2]})
    assert prepare_type_input(source, []) is source


def test_duckdb2_compatibility_defaults():
    import duckdb
    from mdtpdb.runtime.worker_limits import configure_duckdb_compatibility

    connection = duckdb.connect(":memory:")
    try:
        configure_duckdb_compatibility(connection)
        cursor = connection.execute("SELECT NULL AS x")
        assert cursor.description[0][1] == "INTEGER"
        assert connection.execute(
            "SELECT list_transform([1, 2], x -> x + 1)"
        ).fetchall() == [([2, 3],)]
    finally:
        connection.close()


def test_duckdb2_parser_literals_and_regex():
    import sqlglot
    from mdtpdb.sql.dialect import MdtpDuckDB

    regex = sqlglot.parse_one("SELECT 'abc' ~ 'b'", read=MdtpDuckDB)
    assert regex.sql(dialect=MdtpDuckDB) == "SELECT REGEXP_MATCHES('abc', 'b')"

    bits = sqlglot.parse_one("SELECT B'1010'", read=MdtpDuckDB)
    blob = sqlglot.parse_one("SELECT X'ff'", read=MdtpDuckDB)
    assert bits.sql(dialect=MdtpDuckDB) == "SELECT b'1010'"
    assert blob.sql(dialect=MdtpDuckDB) == "SELECT UNHEX('ff')"
