# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Durable journal for metadata moves (schema changes and DETACH).

A move intent is committed before the filesystem rename. The final metadata
commit removes the intent in the same DuckDB transaction, so a surviving row
always means the move was not committed and must be rolled back at startup.
Only same-filesystem renames are supported; cross-filesystem copies are
deliberately rejected for now.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.logger import log
from mdtpdb.storage.files.store import fsync_directory

MOVE_TABLE_NAME = "catalog_move"

MOVE_TABLE_DDL = f"""
CREATE TABLE IF NOT EXISTS {MOVE_TABLE_NAME} (
    operation_id VARCHAR PRIMARY KEY,
    kind VARCHAR NOT NULL,
    table_id BIGINT,
    partition_id BIGINT,
    target_schema_id BIGINT,
    source_path VARCHAR NOT NULL,
    target_path VARCHAR NOT NULL,
    created_at TIMESTAMP DEFAULT current_timestamp
)
""".strip()


@dataclass(frozen=True)
class MoveIntent:
    """One filesystem move that must be completed or rolled back."""

    operation_id: str
    kind: str
    table_id: int | None
    partition_id: int | None
    target_schema_id: int | None
    source_path: str
    target_path: str


class CatalogMoveJournal:
    """Persistence and crash recovery for in-flight catalog moves."""

    def __init__(self, repository) -> None:
        self.repository = repository

    @property
    def _connection(self):
        return self.repository.con

    def new_intent(
        self,
        *,
        kind: str,
        table_id: int | None,
        source_path: str | Path,
        target_path: str | Path,
        partition_id: int | None = None,
        target_schema_id: int | None = None,
    ) -> MoveIntent:
        return MoveIntent(
            operation_id=uuid4().hex,
            kind=kind,
            table_id=table_id,
            partition_id=partition_id,
            target_schema_id=target_schema_id,
            source_path=str(Path(source_path).resolve()),
            target_path=str(Path(target_path).resolve(strict=False)),
        )

    def validate_paths(self, intent: MoveIntent) -> None:
        source = Path(intent.source_path)
        target = Path(intent.target_path)
        if not source.is_dir():
            raise CatalogError(f"move source is not a directory: {source}")
        if target.exists():
            raise CatalogError(f"move target already exists: {target}")
        parent = target.parent
        if not parent.is_dir():
            raise CatalogError(f"move target parent does not exist: {parent}")
        try:
            same_device = source.stat().st_dev == parent.stat().st_dev
        except OSError as exc:
            raise CatalogError(f"cannot inspect move paths: {exc}") from exc
        if not same_device:
            raise CatalogError(
                "move target must be on the same filesystem as the source "
                "(cross-filesystem moves are not supported)"
            )

    def _execute_write(self, sql: str, params: list[object]) -> None:
        connection = self._connection
        connection.execute("BEGIN TRANSACTION")
        try:
            connection.execute(sql, params)
            connection.execute("COMMIT")
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except Exception:
                pass
            raise

    def begin(self, intent: MoveIntent) -> None:
        self.validate_paths(intent)
        self._execute_write(
            f"INSERT INTO {MOVE_TABLE_NAME} "
            "(operation_id, kind, table_id, partition_id, target_schema_id, "
            "source_path, target_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                intent.operation_id,
                intent.kind,
                intent.table_id,
                intent.partition_id,
                intent.target_schema_id,
                intent.source_path,
                intent.target_path,
            ],
        )

    def abort(self, operation_id: str) -> None:
        self._execute_write(
            f"DELETE FROM {MOVE_TABLE_NAME} WHERE operation_id = ?",
            [operation_id],
        )

    def pending(self) -> list[MoveIntent]:
        rows = self._connection.execute(
            f"SELECT operation_id, kind, table_id, partition_id, "
            f"target_schema_id, source_path, target_path "
            f"FROM {MOVE_TABLE_NAME} ORDER BY created_at, operation_id"
        ).fetchall()
        return [MoveIntent(*row) for row in rows]

    def rename(self, intent: MoveIntent) -> None:
        source = Path(intent.source_path)
        target = Path(intent.target_path)
        try:
            os.rename(source, target)
        except OSError as exc:
            raise CatalogError(f"cannot rename {source} -> {target}: {exc}") from exc
        fsync_directory(source.parent)
        fsync_directory(target.parent)

    def rollback(self, intent: MoveIntent) -> None:
        source = Path(intent.source_path)
        target = Path(intent.target_path)
        try:
            os.rename(target, source)
        except OSError as exc:
            raise CatalogError(
                f"cannot roll back {target} -> {source}: {exc}"
            ) from exc
        fsync_directory(target.parent)
        fsync_directory(source.parent)

    def recover_pending(self) -> list[MoveIntent]:
        """Resolve intents left by a crashed process before loading metadata.

        The final catalog transaction deletes the intent, so any surviving
        row means the metadata commit did not happen. A completed rename is
        therefore rolled back to the source.
        """
        recovered: list[MoveIntent] = []
        for intent in self.pending():
            source = Path(intent.source_path)
            target = Path(intent.target_path)
            source_exists = source.is_dir()
            target_exists = target.is_dir()
            if source_exists and not target_exists:
                self.abort(intent.operation_id)
                log.info(
                    "catalog: cleared unused move intent %s (%s)",
                    intent.operation_id,
                    intent.kind,
                )
                recovered.append(intent)
                continue
            if not source_exists and target_exists:
                self.rollback(intent)
                self.abort(intent.operation_id)
                log.warning(
                    "catalog: rolled back incomplete move %s (%s): %s -> %s",
                    intent.operation_id,
                    intent.kind,
                    target,
                    source,
                )
                recovered.append(intent)
                continue
            raise CatalogError(
                f"cannot recover move {intent.operation_id} ({intent.kind}): "
                f"source_exists={source_exists}, target_exists={target_exists}"
            )
        return recovered
