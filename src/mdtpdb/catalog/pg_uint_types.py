# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""pguint-compatible PostgreSQL wire types for DuckDB unsigned integers."""

from __future__ import annotations

from dataclasses import dataclass

# Fixed OIDs are shared with datafusion_pg_catalog::lazy_catalog::PG_UINT_TYPE_DEFS.
PG_UINT_SCHEMA = "mdp"


@dataclass(frozen=True)
class PgUintType:
    duckdb_name: str
    pg_name: str
    oid: int
    array_oid: int


PG_UINT_TYPES: dict[str, PgUintType] = {
    "UTINYINT": PgUintType("UTINYINT", "uint1", 1_900_000_001, 1_900_000_002),
    "USMALLINT": PgUintType("USMALLINT", "uint2", 1_900_000_003, 1_900_000_004),
    "UINTEGER": PgUintType("UINTEGER", "uint4", 1_900_000_005, 1_900_000_006),
    "UBIGINT": PgUintType("UBIGINT", "uint8", 1_900_000_007, 1_900_000_008),
}

PG_UINT_PG_NAMES: dict[int, str] = {}
for _type in PG_UINT_TYPES.values():
    PG_UINT_PG_NAMES[_type.oid] = _type.pg_name
    PG_UINT_PG_NAMES[_type.array_oid] = "_" + _type.pg_name

PG_UINT_RESERVED_NAMES: frozenset[str] = frozenset(
    name
    for type_info in PG_UINT_TYPES.values()
    for name in (type_info.pg_name, "_" + type_info.pg_name)
)

PG_UINT_DDL_ALIASES: dict[str, str] = {
    "uint1": "UTINYINT",
    "uint2": "USMALLINT",
    "uint4": "UINTEGER",
    "uint8": "UBIGINT",
}


def uint_type_for_duckdb(data_type: object) -> tuple[PgUintType, bool] | None:
    """Return ``(type, is_array)`` for a top-level DuckDB unsigned type."""

    raw = str(data_type or "").strip().upper()
    if not raw:
        return None
    base = raw.split("[", 1)[0].strip()
    type_info = PG_UINT_TYPES.get(base)
    if type_info is None:
        return None
    return type_info, "[" in raw


def uint_field_markers(description) -> dict[int, dict[bytes, bytes]]:
    markers: dict[int, dict[bytes, bytes]] = {}
    for index, entry in enumerate(description):
        parsed = uint_type_for_duckdb(entry[1])
        if parsed is None:
            continue
        type_info, is_array = parsed
        markers[index] = uint_field_metadata(
            type_info, is_array=is_array
        )
    return markers


def uint_field_metadata(
    type_info: PgUintType, *, is_array: bool
) -> dict[bytes, bytes]:
    metadata = {
        b"mdtpdb.pg_type_oid": str(type_info.oid).encode("ascii"),
        b"mdtpdb.pg_type_name": type_info.pg_name.encode("utf-8"),
        b"mdtpdb.pg_type_schema": PG_UINT_SCHEMA.encode("utf-8"),
    }
    if is_array:
        metadata[b"mdtpdb.pg_type_array_oid"] = str(
            type_info.array_oid
        ).encode("ascii")
    return metadata
