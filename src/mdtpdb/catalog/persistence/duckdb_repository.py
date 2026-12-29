# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Metadata catalog storage in DuckDB.

`catalog_*` tables are derived from dataclass fields:

- field type -> SQL type (`int` -> INTEGER, `str` -> VARCHAR, etc.);
- `Optional[...]` and `int | AutoID` are unwrapped to the "useful" type;
- `list[str]` is stored as JSON text in VARCHAR;
- fields with `metadata={"storage": False}` are not stored (they are
  in-process navigation: tables/views/schemas dicts, the columns list).

The list of types comes from the class tree `MetadataEntity.all()`: there is
no separate registry that could be accidentally cleared.
"""

import json
import os
import types as pytypes
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Union, get_args, get_origin
from zoneinfo import ZoneInfo

from mdtpdb.catalog.metadata.model import Metadata, MetadataEntity, MetadataObject
from mdtpdb.catalog.metadata.codec import decode_change_set, encode_change_set
from mdtpdb.catalog.persistence.move_journal import MOVE_TABLE_DDL, MOVE_TABLE_NAME
from mdtpdb.catalog.persistence.repository import MetadataRepository
from mdtpdb.storage.files.store import fsync_directory, fsync_file

CHANGE_LOG_TABLE = "catalog_change_log"
CHANGE_LOG_DDL = f"""
CREATE TABLE IF NOT EXISTS {CHANGE_LOG_TABLE} (
    version BIGINT PRIMARY KEY,
    payload VARCHAR NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""".strip()

REQUEST_TABLE = "catalog_request"
REQUEST_TABLE_DDL = f"""
CREATE TABLE IF NOT EXISTS {REQUEST_TABLE} (
    request_id VARCHAR PRIMARY KEY,
    kind VARCHAR NOT NULL,
    status VARCHAR NOT NULL DEFAULT 'committed',
    result VARCHAR,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""".strip()

SCALAR_TYPES = {
    int: "INTEGER",
    str: "VARCHAR",
    bytes: "BLOB",
    float: "DOUBLE",
    bool: "BOOLEAN",
}


def _unwrap(tp):
    """`Optional[int]`, `int | AutoID` -> `int`; everything else as is."""
    origin = get_origin(tp)
    if origin is Union or origin is pytypes.UnionType:
        for arg in get_args(tp):
            if arg is type(None) or getattr(arg, "__name__", "") == "AutoID":
                continue
            return arg
        return None
    return tp


def is_string_list(tp) -> bool:
    """`list[str]` (including inside Optional) -> JSON in VARCHAR."""
    tp = _unwrap(tp)
    return get_origin(tp) is list and get_args(tp) == (str,)


def column_type(tp):
    """SQL type for a field type, or None if the type is not stored."""
    tp = _unwrap(tp)
    if tp is None:
        return None
    if is_string_list(tp):
        return "VARCHAR"
    if get_origin(tp) is not None:
        return None
    return SCALAR_TYPES.get(tp)


def encode_value(field, value):
    if value is None:
        return None
    if is_string_list(field.type):
        return json.dumps(list(value), ensure_ascii=False)
    return value


def decode_value(field, value):
    if value is None:
        return None
    if is_string_list(field.type):
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                return [value] if value else []
            return parsed if isinstance(parsed, list) else [parsed]
        return list(value)
    return value


class SQLGenerator:
    """DDL/DML generation for catalog tables."""

    @staticmethod
    def storage_fields(entity_cls) -> list:
        """Fields that are actually stored in the database."""
        result = []
        for f in fields(entity_cls):
            if f.metadata.get("storage", True) is False:
                continue
            if column_type(f.type) is None:
                raise TypeError(
                    f"{entity_cls.__name__}.{f.name}: "
                    f"unsupported storage type {f.type!r}"
                )
            result.append(f)
        return result

    @classmethod
    def _column_defs(cls, entity_cls) -> list[str]:
        defs = []
        for f in cls.storage_fields(entity_cls):
            column = f"{f.name} {column_type(f.type)}"
            if f.name == "id":
                column += " PRIMARY KEY"
            defs.append(column)
        return defs

    @classmethod
    def create_table(cls, entity_cls) -> str:
        """Destructive: DROP + CREATE (tests, explicit reset)."""
        table = entity_cls.__tablename__
        sep = ",\n    "
        return f"""
BEGIN TRANSACTION;
DROP TABLE IF EXISTS {table};
CREATE TABLE {table} (
    {sep.join(cls._column_defs(entity_cls))}
);
COMMIT;
""".strip()

    @classmethod
    def create_table_if_not_exists(cls, entity_cls) -> str:
        """Non-destructive: CREATE only if the table is missing (normal start)."""
        table = entity_cls.__tablename__
        sep = ",\n    "
        return f"""
CREATE TABLE IF NOT EXISTS {table} (
    {sep.join(cls._column_defs(entity_cls))}
);
""".strip()

    @classmethod
    def upsert(cls, entity_cls) -> str:
        table = entity_cls.__tablename__

        names = [f.name for f in cls.storage_fields(entity_cls)]
        values = ", ".join("?" for _ in names)

        updates = [f"{name} = excluded.{name}" for name in names if name != "id"]
        checks = [
            f"{table}.{name} IS DISTINCT FROM excluded.{name}"
            for name in names
            if name != "id"
        ]

        set_sep = ",\n    "
        where_sep = "\n OR "

        return f"""
INSERT INTO {table} ({", ".join(names)})
VALUES ({values})

ON CONFLICT(id)
DO UPDATE SET
    {set_sep.join(updates)}

WHERE
    {where_sep.join(checks)};
""".strip()

    @classmethod
    def select(cls, entity_cls) -> str:
        table = entity_cls.__tablename__
        columns = [f.name for f in cls.storage_fields(entity_cls)]
        return f"""
SELECT
    {", ".join(columns)}
FROM {table}
""".strip()


class DuckDBMetadataRepository(MetadataRepository):

    def __init__(self, connection) -> None:
        self.con = connection

    # --- catalog schema ---------------------------------------------------

    @classmethod
    def entity_classes(cls) -> list[type]:
        return MetadataEntity.all()

    @classmethod
    def reset_catalog_db(cls, con) -> None:
        """Destructively recreates all catalog tables (tests)."""
        for metadata_cls in cls.entity_classes():
            con.execute(SQLGenerator.create_table(metadata_cls))
        con.execute(f"DROP TABLE IF EXISTS {MOVE_TABLE_NAME}")
        con.execute(MOVE_TABLE_DDL)
        con.execute(f"DROP TABLE IF EXISTS {CHANGE_LOG_TABLE}")
        con.execute(CHANGE_LOG_DDL)

    @classmethod
    def ensure_catalog_db(cls, con) -> tuple[list[str], list[str]]:
        """
        Non-destructive catalog schema bootstrap.

        Creates missing tables and adds missing columns (for example, after a
        new dataclass field appears). Deletes nothing.

        Returns (created tables, added columns).
        """
        created: list[str] = []
        altered: list[str] = []

        for metadata_cls in cls.entity_classes():
            table = metadata_cls.__tablename__

            exists = con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                [table],
            ).fetchone()[0] > 0

            if not exists:
                con.execute(SQLGenerator.create_table_if_not_exists(metadata_cls))
                created.append(table)
                continue

            existing_columns = {
                row[0]
                for row in con.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = ?",
                    [table],
                ).fetchall()
            }

            for field in SQLGenerator.storage_fields(metadata_cls):
                if field.name in existing_columns:
                    continue

                con.execute(
                    f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
                    f"{field.name} {column_type(field.type)}"
                )
                altered.append(f"{table}.{field.name}")

        move_exists = con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
            [MOVE_TABLE_NAME],
        ).fetchone()[0] > 0
        if not move_exists:
            con.execute(MOVE_TABLE_DDL)
            created.append(MOVE_TABLE_NAME)

        change_log_exists = con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
            [CHANGE_LOG_TABLE],
        ).fetchone()[0] > 0
        if not change_log_exists:
            con.execute(CHANGE_LOG_DDL)
            created.append(CHANGE_LOG_TABLE)

        request_exists = con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
            [REQUEST_TABLE],
        ).fetchone()[0] > 0
        if not request_exists:
            con.execute(REQUEST_TABLE_DDL)
            created.append(REQUEST_TABLE)

        return created, altered

    def get_request(self, request_id: str) -> dict | None:
        row = self.con.execute(
            f"SELECT request_id, kind, status, result, updated_at "
            f"FROM {REQUEST_TABLE} WHERE request_id = ?",
            [request_id],
        ).fetchone()
        if row is None:
            return None
        return {
            "request_id": row[0],
            "kind": row[1],
            "status": row[2],
            "result": row[3],
            "updated_at": row[4],
        }

    def claim_request(self, request_id: str, kind: str) -> dict | None:
        existing = self.get_request(request_id)
        if existing is not None:
            return existing
        self.con.execute(
            f"INSERT INTO {REQUEST_TABLE} "
            "(request_id, kind, status, result) VALUES (?, ?, 'in_progress', NULL)",
            [request_id, kind],
        )
        return None

    def save_request(
        self,
        request_id: str,
        kind: str,
        result: str,
    ) -> None:
        self.con.execute(
            f"INSERT INTO {REQUEST_TABLE} "
            "(request_id, kind, status, result) "
            "VALUES (?, ?, 'committed', ?) "
            "ON CONFLICT(request_id) DO UPDATE SET "
            "kind = excluded.kind, status = 'committed', "
            "result = excluded.result, updated_at = now()",
            [request_id, kind, result],
        )

    def release_request(self, request_id: str) -> None:
        self.con.execute(
            f"DELETE FROM {REQUEST_TABLE} "
            "WHERE request_id = ? AND status = 'in_progress'",
            [request_id],
        )

    def clear_in_progress_requests(self) -> int:
        row = self.con.execute(
            f"SELECT count(*) FROM {REQUEST_TABLE} "
            "WHERE status = 'in_progress'"
        ).fetchone()
        count = int(row[0] or 0) if row else 0
        if count:
            self.con.execute(
                f"DELETE FROM {REQUEST_TABLE} WHERE status = 'in_progress'"
            )
        return count

    # --- data -------------------------------------------------------------

    def delete_object(self, entity_cls, obj_id: int) -> None:
        """Delete a single catalog row (used by DROP)."""
        table = entity_cls.__tablename__
        self.con.execute(f"DELETE FROM {table} WHERE id = ?", [obj_id])

    def save_object(self, obj) -> None:
        sql = SQLGenerator.upsert(type(obj))
        values = [
            encode_value(f, getattr(obj, f.name))
            for f in SQLGenerator.storage_fields(type(obj))
        ]
        self.con.execute(sql, values)

    def load_objects(self, metadata_cls) -> None:
        cursor = self.con.execute(SQLGenerator.select(metadata_cls))
        columns = [description[0] for description in cursor.description]

        for row in cursor.fetchall():
            data = dict(zip(columns, row))
            for field in SQLGenerator.storage_fields(metadata_cls):
                if field.name in data:
                    data[field.name] = decode_value(field, data[field.name])
            metadata_cls(**data)

    def save(self, metadata=None) -> None:
        """Full save used at startup, migrations and an explicit repair."""
        catalog = MetadataObject.catalog
        if catalog is None:
            return

        self.con.execute("BEGIN TRANSACTION")
        try:
            for metadata_cls in MetadataEntity.all():
                for obj in catalog.get_all(metadata_cls):
                    self.save_object(obj)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        catalog.clear_changes()

    def current_version(self) -> int:
        """Committed catalog version; zero for a catalog without commits."""
        row = self.con.execute(
            f"SELECT COALESCE(MAX(version), 0) FROM {CHANGE_LOG_TABLE}"
        ).fetchone()
        return int(row[0] or 0)

    def last_change_at(self):
        """UTC timestamp of the newest committed catalog change, if any.

        DuckDB stores ``created_at`` as a timezone-naive TIMESTAMP cast from
        CURRENT_TIMESTAMP using the catalog session timezone. Convert it back
        explicitly so administrator views do not mix local and UTC timestamps.
        """
        row = self.con.execute(
            f"SELECT created_at FROM {CHANGE_LOG_TABLE} "
            "ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if row is None or row[0] is None:
            return None
        value = row[0]
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc)
        try:
            tz_name = self.con.execute(
                "SELECT current_setting('TimeZone')"
            ).fetchone()[0]
            zone = ZoneInfo(str(tz_name))
        except Exception:
            zone = datetime.now().astimezone().tzinfo
        if zone is None:
            return value
        return value.replace(tzinfo=zone).astimezone(timezone.utc)

    def database_path(self) -> str | None:
        """Return the on-disk path of the main catalog database, if any."""
        for row in self.con.execute("PRAGMA database_list").fetchall():
            if len(row) < 3:
                continue
            path = str(row[2] or "")
            if path and path != ":memory:":
                return path
        return None

    def checkpoint(self) -> None:
        """Fold the WAL into the main catalog file and fsync the result.

        ``CHECKPOINT`` makes the committed catalog a standalone DuckDB file
        and removes the WAL. The explicit file and directory fsync below makes
        the checkpoint durable across a power loss; in-memory test catalogs
        have no path and are skipped.
        """
        path = self.database_path()
        if path is None:
            return
        self.con.execute("CHECKPOINT")
        if os.name == "nt":
            # DuckDB keeps the catalog file open with an exclusive handle on
            # Windows; the CHECKPOINT itself flushes the file, while opening a
            # second handle for fsync is rejected. POSIX gets the explicit
            # file/directory fsync below.
            return
        fsync_file(path)
        fsync_directory(Path(path).parent)

    def change_log_after(self, version: int) -> list[tuple[int, dict]]:
        """Return ordered change sets newer than the given version."""
        rows = self.con.execute(
            f"SELECT version, payload FROM {CHANGE_LOG_TABLE} "
            "WHERE version > ? ORDER BY version",
            [int(version)],
        ).fetchall()
        return [(int(row[0]), json.loads(row[1])) for row in rows]

    def save_changes(
        self,
        *,
        finish_move_id: str | None = None,
        expected_version: int | None = None,
    ) -> int | None:
        """Persist changed objects and their change-log entry atomically.

        The catalog version is allocated and the change-set payload is appended
        in the same transaction as the catalog rows. A failed transaction
        therefore leaves neither a new catalog version nor a change-log record.
        When ``finish_move_id`` is given, the move intent is removed in that same
        transaction.
        """
        catalog = MetadataObject.catalog
        if catalog is None:
            if finish_move_id is None:
                return None
            changed, deleted = {}, {}
        else:
            changed, deleted = catalog.changes()
            if (
                not changed
                and not deleted
                and finish_move_id is None
                and expected_version is None
            ):
                return None

        payload = encode_change_set(changed, deleted)

        self.con.execute("BEGIN TRANSACTION")
        try:
            for metadata_cls in MetadataEntity.all():
                for obj in changed.get(metadata_cls, ()):
                    self.save_object(obj)
            # Children are not FK-linked, so class order is sufficient; this
            # still mirrors the in-memory catalog exactly.
            for metadata_cls in reversed(MetadataEntity.all()):
                for obj_id in deleted.get(metadata_cls, ()):
                    self.delete_object(metadata_cls, obj_id)
            if finish_move_id is not None:
                self.con.execute(
                    f"DELETE FROM {MOVE_TABLE_NAME} WHERE operation_id = ?",
                    [finish_move_id],
                )
            current = self.current_version()
            version = (
                int(expected_version)
                if expected_version is not None
                else current + 1
            )
            if version != current + 1:
                raise ValueError(
                    "catalog version must be the next committed version "
                    f"(expected {current + 1}, got {version})"
                )
            encoded_payload = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            self.con.execute(
                f"INSERT INTO {CHANGE_LOG_TABLE} (version, payload) VALUES (?, ?)",
                [version, encoded_payload],
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        if catalog is not None:
            catalog.clear_changes()
        return version

    def apply_replication_changeset(
        self,
        version: int,
        payload: dict,
    ) -> int:
        """Apply one primary change set at its exact catalog version.

        The decoded entities are applied to the in-memory catalog and persisted
        together with the change-log row in one DuckDB transaction. Callers
        serialize this method with the catalog lock; the repository deliberately
        does not allocate a local version, so a promoted replica continues the
        primary's version sequence.
        """
        target = int(version)
        current = self.current_version()
        if target <= current:
            return current
        if target != current + 1:
            raise ValueError(
                "replication version gap: "
                f"expected {current + 1}, got {target}"
            )
        catalog = MetadataObject.catalog
        if catalog is None:
            raise RuntimeError("catalog is not loaded")
        metadata_cls = {
            cls.__name__: cls for cls in MetadataEntity.all()
        }

        # decode_change_set constructs entities; detach the live catalog while
        # doing that so the caller can apply the set atomically below.
        MetadataObject.catalog = None
        try:
            decoded = decode_change_set(payload)
        finally:
            MetadataObject.catalog = catalog

        for obj in decoded["entities"]:
            cls = type(obj)
            existing = catalog.get(cls, obj.id)
            if existing is not None:
                if (
                    existing.oid != obj.oid
                    and catalog.oids.get(existing.oid) is existing
                ):
                    catalog.oids.pop(existing.oid, None)
                catalog.objects[cls].pop(obj.id, None)
                catalog.dirty.get(cls, {}).pop(obj.id, None)
            catalog.add(obj)
        for record in decoded["deleted"]:
            cls = metadata_cls.get(str(record["kind"]))
            if cls is None:
                raise ValueError(
                    f"unknown replication entity kind: {record['kind']!r}"
                )
            existing = catalog.get(cls, int(record["id"]))
            if existing is not None:
                catalog.remove(existing)

        return int(
            self.save_changes(
                expected_version=target,
            )
            or target
        )

    def load(self) -> Metadata:
        metadata = Metadata.reset()

        for metadata_cls in MetadataEntity.all():
            self.load_objects(metadata_cls)

        metadata.resolve_links()
        if MetadataObject.catalog is not None:
            MetadataObject.catalog.clear_changes()
        return metadata


# Backward compatibility: old code imported these names from this module.
__all__ = [
    "CHANGE_LOG_DDL",
    "CHANGE_LOG_TABLE",
    "DuckDBMetadataRepository",
    "SQLGenerator",
    "column_type",
    "decode_value",
    "encode_value",
    "is_string_list",
]
