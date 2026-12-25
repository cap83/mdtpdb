# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL OID mapping for MAP/STRUCT values and their arrays."""

from __future__ import annotations

import pytest

from mdtpdb.protocols.postgres.handlers.introspection import _pg_type_oid
from mdtpdb.protocols.postgres.pg_complex import (
    is_map_or_struct_array_type,
    is_map_or_struct_type,
)


@pytest.mark.parametrize(
    ("data_type", "oid"),
    [
        ("MAP(VARCHAR, INTEGER)", 114),
        ("STRUCT(a INTEGER, b VARCHAR)", 114),
        ("MAP(VARCHAR, INTEGER)[]", 199),
        ("STRUCT(a INTEGER)[]", 199),
        ("STRUCT(a INTEGER)[][]", 199),
        ("MAP(VARCHAR, STRUCT(a INTEGER)[])", 114),
        ("INTEGER[]", 1007),
    ],
)
def test_map_and_struct_pg_oids(data_type, oid):
    assert _pg_type_oid(data_type) == oid


def test_map_struct_type_classification():
    assert is_map_or_struct_type("MAP(VARCHAR, INTEGER)")
    assert is_map_or_struct_type("STRUCT(a INTEGER, b VARCHAR)")
    assert not is_map_or_struct_type("MAP(VARCHAR, INTEGER)[]")
    assert is_map_or_struct_array_type("MAP(VARCHAR, INTEGER)[]")
    assert is_map_or_struct_array_type("STRUCT(a INTEGER)[][]")
    assert not is_map_or_struct_array_type("INTEGER[]")
