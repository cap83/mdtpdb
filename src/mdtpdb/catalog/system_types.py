# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Fixed PostgreSQL types for DuckDB types that have no exact PG match."""

from __future__ import annotations

import re
from dataclasses import dataclass

from mdtpdb.catalog.pg_uint_types import PG_UINT_TYPES

_ARRAY_SUFFIX_RE = re.compile(r"\s*\[\s*\d*\s*\]\s*$")
_EXTENDED_ARRAY_BASE_TYPES = {
    "HUGEINT",
    "TIMETZ",
    "TIME WITH TIME ZONE",
    "TIMESTAMP_S",
    "TIMESTAMP_MS",
    "INTERVAL",
    "BIT",
    "VARBIT",
}


@dataclass(frozen=True)
class SystemType:
    key: str
    duckdb_name: str | None
    pg_name: str
    oid: int
    array_oid: int
    aliases: tuple[str, ...] = ()
    flight_text: bool = False
    storage_kind: str = "text"
    pg_text: bool = True


SYSTEM_TYPES: tuple[SystemType, ...] = (
    SystemType(
        key="uint16",
        duckdb_name="UHUGEINT",
        pg_name="uint16",
        oid=1_900_000_011,
        array_oid=1_900_000_012,
        aliases=("uhugeint",),
        flight_text=True,
    ),
    SystemType(
        key="time_ns",
        duckdb_name="TIME_NS",
        pg_name="time_ns",
        oid=1_900_000_013,
        array_oid=1_900_000_014,
    ),
    SystemType(
        key="timestamp_ns",
        duckdb_name="TIMESTAMP_NS",
        pg_name="timestamp_ns",
        oid=1_900_000_015,
        array_oid=1_900_000_016,
    ),
    SystemType(
        key="timestamptz_ns",
        duckdb_name="TIMESTAMPTZ_NS",
        pg_name="timestamptz_ns",
        oid=1_900_000_025,
        array_oid=1_900_000_026,
    ),
    SystemType(
        key="bignum",
        duckdb_name="BIGNUM",
        pg_name="bignum",
        oid=1_900_000_017,
        array_oid=1_900_000_018,
        aliases=("varint",),
        flight_text=True,
    ),
    SystemType(
        key="union",
        duckdb_name=None,
        pg_name="union",
        oid=1_900_000_019,
        array_oid=1_900_000_020,
        storage_kind="json",
    ),
    SystemType(
        key="geometry",
        duckdb_name="GEOMETRY",
        pg_name="geometry",
        oid=1_900_000_021,
        array_oid=1_900_000_022,
        storage_kind="text",
    ),
    SystemType(
        key="variant",
        duckdb_name="VARIANT",
        pg_name="variant",
        oid=1_900_000_023,
        array_oid=1_900_000_024,
        flight_text=True,
    ),
)

SYSTEM_TYPES_BY_KEY = {item.key: item for item in SYSTEM_TYPES}
SYSTEM_TYPES_BY_DUCKDB = {
    item.duckdb_name: item
    for item in SYSTEM_TYPES
    if item.duckdb_name is not None
}
SYSTEM_TYPE_ALIASES: dict[str, str] = {}
for _item in SYSTEM_TYPES:
    for _alias in (_item.pg_name, *_item.aliases):
        if _item.key == "union":
            continue
        if _item.duckdb_name is not None:
            _item_alias = _alias.lower()
            SYSTEM_TYPE_ALIASES[_item_alias] = _item.duckdb_name

SYSTEM_TYPE_RESERVED_NAMES: frozenset[str] = frozenset(
    name
    for item in SYSTEM_TYPES
    for name in (
        item.pg_name,
        "_" + item.pg_name,
        *item.aliases,
        *("_" + alias for alias in item.aliases),
    )
) | frozenset(
    name
    for pguint_type in PG_UINT_TYPES.values()
    for name in (pguint_type.pg_name, "_" + pguint_type.pg_name)
)


def system_type_for_duckdb(data_type: object) -> SystemType | None:
    """Return the system type definition for a top-level DuckDB type name."""

    raw = str(data_type or "").strip()
    if not raw:
        return None
    if raw.endswith("[]"):
        return None
    name = raw.upper()
    item = SYSTEM_TYPES_BY_DUCKDB.get(name)
    if item is not None:
        return item
    target = SYSTEM_TYPE_ALIASES.get(raw.lower())
    if target is not None:
        item = SYSTEM_TYPES_BY_DUCKDB.get(target)
        if item is not None:
            return item
    if name.startswith("UNION(") or name == "UNION":
        return SYSTEM_TYPES_BY_KEY["union"]
    if name.startswith("GEOMETRY"):
        return SYSTEM_TYPES_BY_KEY["geometry"]
    return None


def extended_array_info(
    data_type: object,
) -> tuple[str, int, SystemType | None] | None:
    """Return ``(base_type, depth, system_type)`` for an extended array.

    Arrays of the core scalar types keep their native Arrow/PostgreSQL
    representation. Arrays whose element is one of the extended scalar types
    travel as text arrays because Arrow and PostgreSQL have no exact native
    representation for several of them.
    """

    raw = str(data_type or "").strip()
    if not _ARRAY_SUFFIX_RE.search(raw):
        return None
    element = raw
    depth = 0
    while _ARRAY_SUFFIX_RE.search(element):
        element = _ARRAY_SUFFIX_RE.sub("", element).strip()
        depth += 1
    item = system_type_for_duckdb(element)
    if item is not None:
        return element, depth, item
    normalized = re.sub(r"\s+", " ", element.strip().upper())
    if normalized in _EXTENDED_ARRAY_BASE_TYPES:
        return element, depth, None
    return None


def is_union_type(data_type: object) -> bool:
    return str(data_type or "").strip().upper().startswith("UNION")


def is_variant_type(data_type: object) -> bool:
    return str(data_type or "").strip().upper() == "VARIANT"


def is_geometry_type(data_type: object) -> bool:
    return str(data_type or "").strip().upper().startswith("GEOMETRY")


def flight_extension_name(data_type: object) -> bytes | None:
    item = system_type_for_duckdb(data_type)
    if item is None or not item.flight_text:
        return None
    return f"mdtpdb.{item.pg_name}".encode("utf-8")


def system_type_field_markers(
    description,
) -> dict[int, dict[bytes, bytes]]:
    markers: dict[int, dict[bytes, bytes]] = {}
    for index, entry in enumerate(description):
        item = system_type_for_duckdb(entry[1])
        if item is None:
            continue
        markers[index] = {
            b"mdtpdb.pg_type_oid": str(item.oid).encode("ascii"),
            b"mdtpdb.pg_type_name": item.pg_name.encode("utf-8"),
            b"mdtpdb.pg_type_schema": b"mdp",
        }
    return markers
