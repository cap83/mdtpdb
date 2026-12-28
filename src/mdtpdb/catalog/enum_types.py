# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Helpers for named DuckDB ENUM types and their catalog references."""

from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass
from typing import Iterable

import sqlglot
from sqlglot import exp

from mdtpdb.sql.dialect import MdtpDuckDB


@dataclass(frozen=True)
class EnumTypeRef:
    """Lightweight enum descriptor used by query metadata and workers."""

    database_name: str
    schema_name: str
    name: str
    oid: int
    array_oid: int
    labels: tuple[str, ...]

    @property
    def label_list(self) -> list[str]:
        return list(self.labels)


def quote_label(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def duckdb_enum_type(labels: Iterable[str], *, array: bool = False) -> str:
    text = "ENUM(" + ", ".join(quote_label(label) for label in labels) + ")"
    return text + ("[]" if array else "")


def inline_enum_type_name(labels: Iterable[str]) -> str:
    payload = json.dumps(
        list(labels), ensure_ascii=False, separators=(",", ":")
    )
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]
    return f"enum_{digest}"


def enum_labels_from_type(data_type: object) -> tuple[list[str], bool] | None:
    """Return ``(labels, is_array)`` for a top-level DuckDB enum type."""

    raw = str(data_type or "").strip()
    if "ENUM(" not in raw.upper():
        return None
    try:
        expression = sqlglot.parse_one(
            f"CAST(NULL AS {raw})",
            read=MdtpDuckDB,
        )
    except Exception:
        return None
    target = expression.args.get("to")
    is_array = False
    while isinstance(target, exp.DataType) and target.this == exp.DataType.Type.ARRAY:
        is_array = True
        target = target.expressions[0] if target.expressions else None
    if not isinstance(target, exp.DataType) or target.this != exp.DataType.Type.ENUM:
        return None
    labels: list[str] = []
    for item in target.expressions:
        if not isinstance(item, exp.Literal) or not item.is_string:
            return None
        labels.append(str(item.this))
    if not labels:
        return None
    return labels, is_array


def replace_enum_in_type(
    data_type: str,
    old_labels: Iterable[str],
    new_labels: Iterable[str],
) -> str:
    old = duckdb_enum_type(old_labels)
    if old not in data_type:
        return data_type
    return data_type.replace(old, duckdb_enum_type(new_labels))


def enum_refs_from_metadata(metadata) -> list[EnumTypeRef]:
    refs: list[EnumTypeRef] = []
    for database_obj in (getattr(metadata, "databases", {}) or {}).values():
        for schema_obj in database_obj.schemas.values():
            for enum_type in getattr(schema_obj, "enum_types", {}).values():
                refs.append(
                    EnumTypeRef(
                        database_name=database_obj.name,
                        schema_name=schema_obj.name,
                        name=enum_type.name,
                        oid=int(enum_type.oid),
                        array_oid=int(enum_type.array_oid),
                        labels=tuple(enum_type.labels),
                    )
                )
    return refs


def find_enum_ref(
    refs: Iterable[EnumTypeRef],
    labels: Iterable[str],
    *,
    database_name: str | None = None,
) -> EnumTypeRef | None:
    wanted = tuple(labels)
    candidates = list(refs)
    if database_name:
        candidates.sort(
            key=lambda ref: 0
            if ref.database_name.lower() == database_name.lower()
            else 1
        )
    for ref in candidates:
        if ref.labels == wanted:
            return ref
    return None


def register_enum_types(connection, refs: Iterable[EnumTypeRef]) -> None:
    """Install catalog enum types in a session DuckDB connection."""

    for ref in refs:
        schema_name = '"' + ref.schema_name.replace('"', '""') + '"'
        type_name = '"' + ref.name.replace('"', '""') + '"'
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {schema_name}")
        enum_type = duckdb_enum_type(ref.labels)
        connection.execute(
            f"CREATE OR REPLACE TYPE {schema_name}.{type_name} AS {enum_type}"
        )
        # Compatibility alias for DDL generated before named types moved to
        # the mdp system schema (for example public.mood).
        if ref.schema_name.lower() != "public":
            connection.execute("CREATE SCHEMA IF NOT EXISTS \"public\"")
            connection.execute(
                f"CREATE OR REPLACE TYPE \"public\".{type_name} AS {enum_type}"
            )
        connection.execute(
            f"CREATE OR REPLACE TYPE {type_name} AS {enum_type}"
        )


def _enum_types_signature(refs: Iterable[EnumTypeRef]) -> tuple:
    """Order-sensitive identity of the enum slice sent to a session."""

    return tuple(
        (
            ref.database_name,
            ref.schema_name,
            ref.name,
            tuple(ref.labels),
        )
        for ref in refs
    )


class EnumTypeRegistrar:
    """Re-register enum DDL only when the metadata enum slice changes.

    A session worker is long-lived and receives the same enum slice on every
    SELECT. ``CREATE OR REPLACE TYPE`` for every type on every query is the
    dominant setup cost, so remember the last successful slice per connection.
    The cache is deliberately per connection: a restarted worker has an empty
    DuckDB namespace again and must install types from scratch.
    """

    def __init__(self) -> None:
        self._signature: tuple | None = None
        self._connection = None

    def ensure(
        self,
        connection,
        refs: Iterable[EnumTypeRef],
    ) -> bool:
        """Install ``refs`` when needed; return True when DDL was executed."""

        refs = tuple(refs)
        signature = _enum_types_signature(refs)
        if (
            signature == self._signature
            and connection is self._connection
        ):
            return False
        register_enum_types(connection, refs)
        self._signature = signature
        self._connection = connection
        return True
