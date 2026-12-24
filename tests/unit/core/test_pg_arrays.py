# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL array OID mapping for managed LIST columns."""

from __future__ import annotations

import pyarrow as pa
import pytest

from mdtpdb.protocols.postgres.pg_arrays import (
    PG_ARRAY_TYPES,
    array_type_for_duckdb,
    array_type_from_arrow_element,
)


@pytest.mark.parametrize(
    ("duckdb_type", "marker", "array_oid", "element_oid"),
    [
        ("BOOLEAN[]", "bool", 1000, 16),
        ("TINYINT[]", "int2", 1005, 21),
        ("SMALLINT[]", "int2", 1005, 21),
        ("INTEGER[]", "int4", 1007, 23),
        ("BIGINT[]", "int8", 1016, 20),
        ("FLOAT[]", "float4", 1021, 700),
        ("DOUBLE[]", "float8", 1022, 701),
        ("DECIMAL(10,2)[]", "numeric", 1231, 1700),
        ("VARCHAR[]", "text", 1009, 25),
        ("BLOB[]", "bytea", 1001, 17),
        ("DATE[]", "date", 1182, 1082),
        ("TIME[]", "time", 1183, 1083),
        ("TIMESTAMP[]", "timestamp", 1115, 1114),
        ("TIMESTAMP WITH TIME ZONE[]", "timestamptz", 1185, 1184),
        ("UUID[]", "uuid", 2951, 2950),
        ("JSON[]", "json", 199, 114),
    ],
)
def test_actual_postgres_array_oids(
    duckdb_type,
    marker,
    array_oid,
    element_oid,
):
    actual = array_type_for_duckdb(duckdb_type)
    assert actual is not None
    assert actual.marker == marker
    assert actual.array_oid == array_oid
    assert actual.element_oid == element_oid


def test_array_mapping_handles_nested_and_fixed_lists():
    assert array_type_for_duckdb("INTEGER[][]").array_oid == 1007
    assert array_type_for_duckdb("INTEGER[3]").array_oid == 1007
    assert array_type_for_duckdb("VARCHAR[2][]").array_oid == 1009
    assert array_type_for_duckdb("INTEGER") is None


def test_array_mapping_from_arrow_elements():
    assert array_type_from_arrow_element(pa.bool_()).array_oid == 1000
    assert array_type_from_arrow_element(pa.int8()).array_oid == 1005
    assert array_type_from_arrow_element(pa.int32()).array_oid == 1007
    assert array_type_from_arrow_element(pa.int64()).array_oid == 1016
    assert array_type_from_arrow_element(pa.float32()).array_oid == 1021
    assert array_type_from_arrow_element(pa.float64()).array_oid == 1022
    assert array_type_from_arrow_element(pa.string()).array_oid == 1009
    assert array_type_from_arrow_element(pa.binary()).array_oid == 1001
    assert array_type_from_arrow_element(pa.date32()).array_oid == 1182
    assert array_type_from_arrow_element(pa.time64("us")).array_oid == 1183
    assert array_type_from_arrow_element(pa.timestamp("us")).array_oid == 1115
    assert (
        array_type_from_arrow_element(
            pa.timestamp("us", tz="UTC")
        ).array_oid
        == 1185
    )
    assert (
        array_type_from_arrow_element(pa.json_()).array_oid
        == 199
    )
    assert (
        array_type_from_arrow_element(
            pa.list_(pa.list_(pa.int32()))
        ).array_oid
        == 1007
    )


def test_text_array_is_the_unbounded_string_mapping():
    assert "varchar" not in PG_ARRAY_TYPES
    assert array_type_for_duckdb("VARCHAR[]").array_name == "_text"
    assert array_type_for_duckdb("VARCHAR[]").element_oid == 25
