# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL array type metadata for MDTPDB LIST values.

The wire type of a PostgreSQL array is the array OID, not the element type.
The constants below are the actual PostgreSQL 19 catalog values used by the
PG catalog and by the riffq Arrow-to-PG bridge.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pyarrow as pa

PG_ARRAY_METADATA_KEY = b"mdtpdb.pg_array"


@dataclass(frozen=True)
class PgArrayType:
    marker: str
    array_oid: int
    element_oid: int
    array_name: str
    element_name: str


# Product mapping: MDTPDB unbounded strings are PG text, so string lists use
# text[] (1009 / 25), never varchar[] (1015 / 1043).
PG_ARRAY_TYPES: dict[str, PgArrayType] = {
    "bool": PgArrayType("bool", 1000, 16, "_bool", "bool"),
    "bytea": PgArrayType("bytea", 1001, 17, "_bytea", "bytea"),
    "int2": PgArrayType("int2", 1005, 21, "_int2", "int2"),
    "int4": PgArrayType("int4", 1007, 23, "_int4", "int4"),
    "text": PgArrayType("text", 1009, 25, "_text", "text"),
    "int8": PgArrayType("int8", 1016, 20, "_int8", "int8"),
    "float4": PgArrayType("float4", 1021, 700, "_float4", "float4"),
    "float8": PgArrayType("float8", 1022, 701, "_float8", "float8"),
    "timestamp": PgArrayType(
        "timestamp", 1115, 1114, "_timestamp", "timestamp"
    ),
    "date": PgArrayType("date", 1182, 1082, "_date", "date"),
    "time": PgArrayType("time", 1183, 1083, "_time", "time"),
    "timestamptz": PgArrayType(
        "timestamptz", 1185, 1184, "_timestamptz", "timestamptz"
    ),
    "numeric": PgArrayType("numeric", 1231, 1700, "_numeric", "numeric"),
    "uuid": PgArrayType("uuid", 2951, 2950, "_uuid", "uuid"),
    "json": PgArrayType("json", 199, 114, "_json", "json"),
}

# Additional PostgreSQL array names exposed by pg_type discovery.  The product
# does not emit these markers yet, but clients may resolve their OIDs.
PG_ARRAY_TYPE_NAMES: dict[int, str] = {
    array.array_oid: array.array_name
    for array in PG_ARRAY_TYPES.values()
}
PG_ARRAY_TYPE_NAMES.update(
    {
        1015: "_varchar",
        1231: "_numeric",
        2951: "_uuid",
        1115: "_timestamp",
        1185: "_timestamptz",
        1183: "_time",
        1270: "_timetz",
        1561: "_bit",
        1563: "_varbit",
        3807: "_jsonb",
    }
)


def _base_name(value: str) -> str:
    name = re.sub(r"\s+", " ", str(value or "").strip().upper())
    name = re.sub(r"\([^)]*\)", "", name).strip()
    aliases = {
        "BOOL": "BOOLEAN",
        "INT": "INTEGER",
        "REAL": "FLOAT",
        "DOUBLE PRECISION": "DOUBLE",
        "STRING": "VARCHAR",
        "CHARACTER VARYING": "VARCHAR",
        "CHARACTER": "VARCHAR",
        "TIME WITHOUT TIME ZONE": "TIME",
        "TIME WITH TIME ZONE": "TIMETZ",
        "TIMESTAMP WITHOUT TIME ZONE": "TIMESTAMP",
        "TIMESTAMP WITH TIME ZONE": "TIMESTAMPTZ",
    }
    return aliases.get(name, name)


_ARRAY_SUFFIX = re.compile(r"\s*\[\s*\d*\s*\]\s*$")


def _array_element_type(data_type: object) -> str | None:
    text = str(data_type or "").strip()
    element = text
    found = False
    while _ARRAY_SUFFIX.search(element):
        element = _ARRAY_SUFFIX.sub("", element).strip()
        found = True
    return element if found else None


def array_type_for_duckdb(data_type: object) -> PgArrayType | None:
    """Translate a DuckDB LIST type description into PG array metadata.

    PostgreSQL uses the same array OID for one- and multi-dimensional arrays,
    so nested lists map to the base element's array type.  Fixed-length array
    syntax (`T[N]`) maps the same way.
    """
    element = _array_element_type(data_type)
    if element is None:
        return None
    base = _base_name(element)
    marker = {
        "BOOLEAN": "bool",
        "TINYINT": "int2",
        "SMALLINT": "int2",
        "INTEGER": "int4",
        "BIGINT": "int8",
        "FLOAT": "float4",
        "DOUBLE": "float8",
        "DECIMAL": "numeric",
        "NUMERIC": "numeric",
        "VARCHAR": "text",
        "TEXT": "text",
        "BLOB": "bytea",
        "DATE": "date",
        "TIME": "time",
        "TIMESTAMP": "timestamp",
        "TIMESTAMPTZ": "timestamptz",
        "UUID": "uuid",
        "JSON": "json",
    }.get(base)
    return PG_ARRAY_TYPES.get(marker) if marker else None


def array_type_from_arrow_element(data_type) -> PgArrayType | None:
    """Fallback array metadata derived from an Arrow element type."""
    if (
        pa.types.is_list(data_type)
        or pa.types.is_large_list(data_type)
        or pa.types.is_fixed_size_list(data_type)
    ):
        return array_type_from_arrow_element(data_type.value_type)

    if isinstance(data_type, pa.BaseExtensionType):
        name = getattr(data_type, "extension_name", "")
        if name == "arrow.json":
            return PG_ARRAY_TYPES["json"]
        if name in ("uuid", "arrow.uuid", "mdtpdb.uuid"):
            return PG_ARRAY_TYPES["uuid"]

    if pa.types.is_boolean(data_type):
        return PG_ARRAY_TYPES["bool"]
    if (
        pa.types.is_int8(data_type)
        or pa.types.is_uint8(data_type)
        or pa.types.is_int16(data_type)
    ):
        return PG_ARRAY_TYPES["int2"]
    if pa.types.is_int32(data_type) or pa.types.is_uint16(data_type):
        return PG_ARRAY_TYPES["int4"]
    if pa.types.is_int64(data_type) or pa.types.is_uint32(data_type):
        return PG_ARRAY_TYPES["int8"]
    if pa.types.is_uint64(data_type):
        return PG_ARRAY_TYPES["numeric"]
    if pa.types.is_float16(data_type) or pa.types.is_float32(data_type):
        return PG_ARRAY_TYPES["float4"]
    if pa.types.is_float64(data_type):
        return PG_ARRAY_TYPES["float8"]
    if pa.types.is_decimal(data_type):
        return PG_ARRAY_TYPES["numeric"]
    if (
        pa.types.is_string(data_type)
        or pa.types.is_large_string(data_type)
        or pa.types.is_string_view(data_type)
    ):
        return PG_ARRAY_TYPES["text"]
    if pa.types.is_binary(data_type) or pa.types.is_large_binary(data_type):
        return PG_ARRAY_TYPES["bytea"]
    if pa.types.is_date(data_type):
        return PG_ARRAY_TYPES["date"]
    if pa.types.is_time(data_type):
        return PG_ARRAY_TYPES["time"]
    if pa.types.is_timestamp(data_type):
        if data_type.tz is not None:
            return PG_ARRAY_TYPES["timestamptz"]
        return PG_ARRAY_TYPES["timestamp"]
    return None


def array_type_by_marker(marker: str) -> PgArrayType | None:
    return PG_ARRAY_TYPES.get(str(marker))


def array_type_by_oid(oid: int) -> PgArrayType | None:
    for array in PG_ARRAY_TYPES.values():
        if array.array_oid == oid:
            return array
    return None
