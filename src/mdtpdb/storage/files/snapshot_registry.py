# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Persistent lifecycle records for hardlink folder snapshots.

A snapshot is created as an active record. The backup caller marks it finished
when copying is complete; TTL starts at that point. Expired finished snapshots
are removed by :meth:`FolderSnapshotRegistry.purge_expired`. Deleting a
snapshot removes only the snapshot links, never the source files.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from mdtpdb.storage.files.folder_snapshot import (
    FolderSnapshot,
    snapshot_folder,
)
from mdtpdb.storage.files.store import fsync_directory


class SnapshotRegistryError(RuntimeError):
    """A snapshot registry operation failed."""


class SnapshotNotFoundError(SnapshotRegistryError):
    """A snapshot id is not present in the registry."""


@dataclass(frozen=True)
class FolderSnapshotRecord:
    snapshot_id: str
    source: Path
    target: Path
    created_at: str
    state: str
    files: int
    directories: int
    size_bytes: int
    mode: str
    ttl_seconds: int | None = None
    finished_at: str | None = None
    expires_at: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "snapshot_id": self.snapshot_id,
            "source": str(self.source),
            "target": str(self.target),
            "created_at": self.created_at,
            "state": self.state,
            "files": self.files,
            "directories": self.directories,
            "size_bytes": self.size_bytes,
            "mode": self.mode,
            "ttl_seconds": self.ttl_seconds,
            "finished_at": self.finished_at,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FolderSnapshotRecord":
        try:
            return cls(
                snapshot_id=str(data["snapshot_id"]),
                source=Path(data["source"]),
                target=Path(data["target"]),
                created_at=str(data["created_at"]),
                state=str(data["state"]),
                files=int(data["files"]),
                directories=int(data["directories"]),
                size_bytes=int(data["size_bytes"]),
                mode=str(data.get("mode") or "hardlink"),
                ttl_seconds=(
                    int(data["ttl_seconds"])
                    if data.get("ttl_seconds") is not None
                    else None
                ),
                finished_at=data.get("finished_at"),
                expires_at=data.get("expires_at"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise SnapshotRegistryError(
                f"invalid snapshot record: {exc}"
            ) from exc


def _absolute(path: Path | str) -> Path:
    value = Path(path).expanduser()
    if not value.is_absolute():
        value = Path.cwd() / value
    return value.resolve(strict=False)


def _utc(value: datetime | None = None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _validate_ttl(ttl_seconds: int | None) -> int | None:
    if ttl_seconds is None:
        return None
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
        raise ValueError("ttl_seconds must be an integer or None")
    if ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive")
    return ttl_seconds


class FolderSnapshotRegistry:
    """Thread-safe persistent registry of folder snapshots."""

    _ID = re.compile(r"^[A-Za-z0-9._-]+$")

    def __init__(self, root: Path | str) -> None:
        self.root = _absolute(root)
        self._lock = threading.RLock()

    def _record_path(self, snapshot_id: str) -> Path:
        if (
            not snapshot_id
            or self._ID.fullmatch(snapshot_id) is None
            or snapshot_id in (".", "..")
        ):
            raise SnapshotRegistryError(f"invalid snapshot id: {snapshot_id!r}")
        return self.root / f"{snapshot_id}.json"

    def _write_record(self, record: FolderSnapshotRecord) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._record_path(record.snapshot_id)
        temporary = path.with_name(
            f".{path.name}.{uuid4().hex}.tmp"
        )
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(record.to_dict(), handle, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            fsync_directory(path.parent)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def _load_record(self, snapshot_id: str) -> FolderSnapshotRecord | None:
        path = self._record_path(snapshot_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SnapshotRegistryError(
                f"cannot read snapshot record '{path}': {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise SnapshotRegistryError(
                f"snapshot record '{path}' must be a JSON object"
            )
        record = FolderSnapshotRecord.from_dict(data)
        if record.snapshot_id != snapshot_id:
            raise SnapshotRegistryError(
                f"snapshot id mismatch in '{path}': "
                f"{record.snapshot_id!r} != {snapshot_id!r}"
            )
        return record

    def _delete_record_file(self, snapshot_id: str) -> None:
        path = self._record_path(snapshot_id)
        path.unlink(missing_ok=True)
        fsync_directory(path.parent)

    @staticmethod
    def _safe_delete_target(record: FolderSnapshotRecord) -> bool:
        target = record.target
        source = record.source
        if target == source:
            raise SnapshotRegistryError(
                f"refusing to delete snapshot source '{source}'"
            )
        if target.is_relative_to(source) or source.is_relative_to(target):
            raise SnapshotRegistryError(
                f"snapshot target/source overlap: {target} / {source}"
            )
        if target.is_symlink():
            raise SnapshotRegistryError(
                f"snapshot target is a symlink: {target}"
            )
        if not target.exists():
            return False
        if not target.is_dir():
            raise SnapshotRegistryError(
                f"snapshot target is not a directory: {target}"
            )
        shutil.rmtree(target)
        fsync_directory(target.parent)
        return True

    def create(
        self,
        source: Path | str,
        target: Path | str | None = None,
        *,
        ttl_seconds: int | None = None,
        skip_hidden: bool = False,
    ) -> FolderSnapshotRecord:
        ttl = _validate_ttl(ttl_seconds)
        result: FolderSnapshot = snapshot_folder(
            source,
            target,
            skip_hidden=skip_hidden,
        )
        record = FolderSnapshotRecord(
            snapshot_id=result.snapshot_id,
            source=result.source,
            target=result.target,
            created_at=result.created_at,
            state="active",
            files=result.files,
            directories=result.directories,
            size_bytes=result.size_bytes,
            mode=result.mode,
            ttl_seconds=ttl,
        )
        try:
            with self._lock:
                self._write_record(record)
        except Exception:
            try:
                self._safe_delete_target(record)
            except Exception:
                pass
            raise
        return record

    def get(self, snapshot_id: str) -> FolderSnapshotRecord:
        with self._lock:
            record = self._load_record(snapshot_id)
        if record is None:
            raise SnapshotNotFoundError(
                f"snapshot '{snapshot_id}' does not exist"
            )
        return record

    def list(self) -> list[FolderSnapshotRecord]:
        with self._lock:
            if not self.root.exists():
                return []
            records = []
            for path in sorted(self.root.glob("*.json")):
                snapshot_id = path.stem
                try:
                    if self._record_path(snapshot_id) != path:
                        continue
                    record = self._load_record(snapshot_id)
                except SnapshotRegistryError:
                    continue
                if record is not None:
                    records.append(record)
            return sorted(
                records,
                key=lambda record: (record.created_at, record.snapshot_id),
            )

    def finish(
        self,
        snapshot_id: str,
        *,
        now: datetime | None = None,
    ) -> FolderSnapshotRecord:
        with self._lock:
            record = self._load_record(snapshot_id)
            if record is None:
                raise SnapshotNotFoundError(
                    f"snapshot '{snapshot_id}' does not exist"
                )
            if record.state == "finished":
                return record
            finished = _utc(now)
            expires = (
                finished + timedelta(seconds=record.ttl_seconds)
                if record.ttl_seconds is not None
                else None
            )
            record = FolderSnapshotRecord(
                snapshot_id=record.snapshot_id,
                source=record.source,
                target=record.target,
                created_at=record.created_at,
                state="finished",
                files=record.files,
                directories=record.directories,
                size_bytes=record.size_bytes,
                mode=record.mode,
                ttl_seconds=record.ttl_seconds,
                finished_at=finished.isoformat(),
                expires_at=expires.isoformat() if expires else None,
            )
            self._write_record(record)
            return record

    def delete(self, snapshot_id: str) -> bool:
        with self._lock:
            record = self._load_record(snapshot_id)
            if record is None:
                return False
            try:
                self._safe_delete_target(record)
                self._delete_record_file(snapshot_id)
            except OSError as exc:
                raise SnapshotRegistryError(
                    f"cannot delete snapshot '{snapshot_id}': {exc}"
                ) from exc
        return True

    def purge_expired(
        self,
        *,
        now: datetime | None = None,
    ) -> list[str]:
        current = _utc(now)
        deleted: list[str] = []
        for record in self.list():
            if record.state != "finished" or not record.expires_at:
                continue
            try:
                expires = datetime.fromisoformat(record.expires_at)
            except ValueError:
                continue
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires > current:
                continue
            try:
                if self.delete(record.snapshot_id):
                    deleted.append(record.snapshot_id)
            except Exception:
                # TTL cleanup is best-effort; a later sweep retries.
                continue
        return deleted
