# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Validation of managed LIST target values."""

from __future__ import annotations

import pyarrow as pa
import pytest

from mdtpdb.storage.list_types import (
    is_list_data_type,
    list_column_types,
    validate_list_columns,
)


def test_list_type_detection_and_column_mapping():
    assert is_list_data_type("INTEGER[]")
    assert is_list_data_type("INTEGER[][]")
    assert is_list_data_type("UUID[3]")
    assert not is_list_data_type("INTEGER")
    columns = list_column_types(
        [
            {"name": "u", "data_type": "UUID[]"},
            {"name": "j", "data_type": "JSON[]"},
            {"name": "x", "data_type": "VARCHAR"},
            {"name": "m", "data_type": "INTEGER[][]"},
        ]
    )
    assert columns == {
        "u": "UUID[]",
        "j": "JSON[]",
        "m": "INTEGER[][]",
    }


def test_valid_list_targets_are_accepted():
    data = pa.table(
        {
            "u": pa.array(
                [["00000000-0000-0000-0000-000000000001"], None],
                type=pa.list_(pa.string()),
            ),
            "j": pa.array(
                [['{"a": 1}'], None],
                type=pa.list_(pa.string()),
            ),
            "m": pa.array(
                [[[1, 2], [3]], None],
                type=pa.list_(pa.list_(pa.int32())),
            ),
        }
    )
    validate_list_columns(
        data,
        {"u": "UUID[]", "j": "JSON[]", "m": "INTEGER[][]"},
    )


def test_invalid_list_targets_are_rejected():
    data = pa.table(
        {
            "u": pa.array([["bad"]], type=pa.list_(pa.string())),
            "j": pa.array([["not json"]], type=pa.list_(pa.string())),
        }
    )
    with pytest.raises(ValueError, match="list column"):
        validate_list_columns(data, {"u": "UUID[]", "j": "JSON[]"})


def test_empty_ingest_is_not_validated():
    data = pa.table(
        {"u": pa.array([], type=pa.list_(pa.string()))}
    )
    validate_list_columns(data, {"u": "UUID[]"})
