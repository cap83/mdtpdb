# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Arrow/Parquet helpers for managed JSON columns."""

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from mdtpdb.storage.json_types import (
    json_column_names,
    json_schema_column_names,
    prepare_json_input,
    with_json_columns,
)


def test_json_column_names_from_catalog_metadata():
    columns = [
        SimpleNamespace(name="id", data_type="BIGINT"),
        SimpleNamespace(name="payload", data_type="json"),
        SimpleNamespace(name="extra", data_type="VARCHAR"),
    ]
    assert json_column_names(columns) == ["payload"]
    assert json_column_names([{"name": "v", "data_type": "JSON"}]) == ["v"]


def test_with_json_columns_writes_parquet_json_logical_type(workdir):
    table = pa.table(
        {
            "id": [1, 2],
            "payload": ['{"a": 1}', None],
            "plain": ["x", "y"],
        }
    )
    result = with_json_columns(table, ["PAYLOAD"])

    assert result.schema.field("payload").type == pa.json_()
    assert result.schema.field("plain").type == pa.string()

    path = workdir / "json.parquet"
    pq.write_table(result, path)

    connection = duckdb.connect()
    try:
        parquet_schema = connection.execute(
            "SELECT name, logical_type, converted_type "
            "FROM parquet_schema(?) WHERE name = 'payload'",
            [str(path)],
        ).fetchall()
        assert parquet_schema == [("payload", "JsonType()", "JSON")]
        row = connection.execute(
            "SELECT typeof(payload), json_extract_string(payload, '$.a') "
            "FROM read_parquet(?) WHERE id = 1",
            [str(path)],
        ).fetchone()
        assert row == ("JSON", "1")
    finally:
        connection.close()


def test_with_json_columns_is_idempotent():
    table = pa.table({"payload": pa.array(['{"a": 1}'], type=pa.json_())})
    result = with_json_columns(table, ["payload"])
    assert result.schema.field("payload").type == pa.json_()
    assert json_schema_column_names(result.schema) == ["payload"]


def test_validate_json_columns_accepts_and_rejects():
    valid = prepare_json_input(
        pa.table({"payload": ['{"a": 1}', None]}),
        ["payload"],
        validate=True,
    )
    assert valid.to_pydict() == {"payload": ['{"a": 1}', None]}

    with pytest.raises(ValueError, match="invalid JSON"):
        prepare_json_input(
            pa.table({"payload": ["not json"]}),
            ["payload"],
            validate=True,
        )
