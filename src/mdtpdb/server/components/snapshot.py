# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-side folder snapshot entrypoint and TTL cleanup.

This is the first barrier layer: pause the DML scheduler, wait for active
DML jobs to finish, take the hardlink snapshot, then resume. Ingestion,
compaction and catalog DDL are not gated by this mixin yet; those write paths
must be added before this is a complete server-wide snapshot barrier.
"""

from __future__ import annotations

from pathlib import Path
import threading
from datetime import datetime, timezone

from mdtpdb.restore_backup import (
    RESTORE_MANIFEST_FORMAT,
    write_restore_manifest,
)
from mdtpdb.runtime.logger import log
from mdtpdb.storage.files.s3 import is_s3_uri
from mdtpdb.storage.files.snapshot_registry import FolderSnapshotRegistry


class SnapshotReaper(threading.Thread):
    """Remove finished snapshots whose TTL has expired."""

    def __init__(
        self,
        registry: FolderSnapshotRegistry,
        interval_seconds: int = 60,
    ) -> None:
        super().__init__(name="mdtpdb-snapshot-reaper", daemon=True)
        self.registry = registry
        self.interval_seconds = max(1, int(interval_seconds))
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            self.sweep()

    def sweep(self) -> list[str]:
        try:
            return self.registry.purge_expired()
        except Exception:
            log.exception("snapshots: TTL sweep failed")
            return []


def _local_root(value: object) -> Path | None:
    if not value or is_s3_uri(str(value)):
        return None
    return Path(str(value)).expanduser().resolve(strict=False)


def _find_database(metadata, name: str | None):
    if not name:
        return None
    for database in (getattr(metadata, "databases", {}) or {}).values():
        if str(getattr(database, "name", "")).lower() == name.lower():
            return database
    raise ValueError(f"database '{name}' does not exist")


def _backup_data_roots(
    metadata,
    *,
    database=None,
    aliases: dict[Path, set[str]] | None = None,
) -> list[Path]:
    """Managed local folders that must be snapshotted for a full backup."""
    databases = list((getattr(metadata, "databases", {}) or {}).values())
    if database is not None:
        databases = [database]

    database_roots: list[Path] = []
    for database_item in databases:
        location = getattr(database_item, "location", None)
        root = _local_root(location)
        if root is not None:
            database_roots.append(root)
            if aliases is not None:
                aliases.setdefault(root, set()).add(str(location))

    roots = list(database_roots)
    for database_item in databases:
        for schema in (
            getattr(database_item, "schemas", {}) or {}
        ).values():
            for table in (getattr(schema, "tables", {}) or {}).values():
                if not (
                    getattr(table, "files", None)
                    or getattr(table, "partition_strategy", None)
                ):
                    continue
                location = getattr(table, "location", None)
                if not location:
                    location = (
                        Path(str(database_item.location))
                        / schema.name
                        / table.name
                    )
                root = _local_root(location)
                if root is None:
                    continue
                if any(
                    root == database_root
                    or root.is_relative_to(database_root)
                    for database_root in database_roots
                ):
                    continue
                roots.append(root)
                if aliases is not None:
                    aliases.setdefault(root, set()).add(str(location))

    minimal: list[Path] = []
    for root in sorted(
        set(roots),
        key=lambda item: (len(item.parts), str(item)),
    ):
        if any(
            root == existing or root.is_relative_to(existing)
            for existing in minimal
        ):
            continue
        minimal.append(root)
    return minimal


class ServerSnapshotMixin:
    """Server mixin for folder snapshot lifecycle and the DML barrier."""

    def snapshot_folder(
        self,
        folder: str,
        target: str | None = None,
        *,
        ttl_seconds: int | None = None,
        timeout: float | None = None,
    ) -> dict:
        """Snapshot one folder, waiting for active DML jobs first.

        New DML submissions remain in the durable queue while the scheduler is
        paused; they are not applied until the snapshot is complete and the
        scheduler resumes. A snapshot starts as ``active``. Call
        :meth:`finish_snapshot` when copying is complete to start its TTL.
        """
        self.assert_writable("folder snapshots")
        queue = getattr(self, "dml_queue", None)
        paused = False
        if queue is not None:
            queue.pause(timeout=timeout)
            paused = True
        try:
            record = self.snapshot_registry.create(
                folder,
                target,
                ttl_seconds=ttl_seconds,
            )
            return record.to_dict()
        finally:
            if paused:
                queue.resume()

    def begin_backup(
        self,
        metadata_path: str,
        *,
        ttl_seconds: int | None = None,
        timeout: float | None = None,
        user: str | None = None,
        database: str | None = None,
        restore_manifest_path: str | None = None,
    ) -> dict:
        """Create a metadata backup plus hardlink snapshots of data roots.

        DML is paused and active jobs are allowed to finish. A catalog reader
        lease pins the file set while the metadata backup and snapshots are
        created, so ingestion/compaction/DDL additions cannot remove the files
        referenced by the metadata backup. Snapshot folders skip hidden
        staging/temp entries.
        """
        self.assert_writable("full backup")
        target = str(metadata_path or "").strip()
        if not target:
            raise ValueError("begin_backup: metadata_path is required")
        metadata = getattr(self, "metadata", None)
        selected_database = _find_database(metadata, database)
        database_name = (
            str(selected_database.name)
            if selected_database is not None
            else None
        )

        queue = getattr(self, "dml_queue", None)
        paused = False
        lease_token: str | None = None
        metadata_result: dict | None = None
        created = []
        try:
            if queue is not None:
                queue.pause(timeout=timeout)
                paused = True

            lease = self.catalog.acquire_reader_lease(
                owner="full-backup",
            )
            lease_token = str(lease["token"])

            metadata_result = self.backup_metadata(
                target,
                user=user,
                database=database_name,
            )
            version = metadata_result.get("snapshot_version")
            if version is None:
                version = self.metadata_store.version
            version = int(version)
            aliases: dict[Path, set[str]] = {}
            roots = _backup_data_roots(
                metadata,
                database=selected_database,
                aliases=aliases,
            )

            records = []
            for root in roots:
                record = self.snapshot_registry.create(
                    root,
                    ttl_seconds=ttl_seconds,
                    skip_hidden=True,
                )
                created.append(record)
                records.append(record.to_dict())
            manifest_path = (
                Path(restore_manifest_path)
                if restore_manifest_path
                else Path(f"{metadata_result['path']}.restore.json")
            )
            manifest = {
                "format": RESTORE_MANIFEST_FORMAT,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "catalog_version": version,
                "database": database_name,
                "metadata_path": metadata_result["path"],
                "metadata_size_bytes": metadata_result.get("size_bytes"),
                "cwd": str(Path.cwd()),
                "ttl_seconds": ttl_seconds,
                "snapshots": [
                    {
                        "snapshot_id": record["snapshot_id"],
                        "source": record["source"],
                        "snapshot": record["target"],
                        "source_aliases": sorted(
                            aliases.get(Path(record["source"]), set())
                        ),
                        "files": record["files"],
                        "directories": record["directories"],
                        "size_bytes": record["size_bytes"],
                        "mode": record["mode"],
                    }
                    for record in records
                ],
            }
            written_manifest = write_restore_manifest(
                manifest_path,
                manifest,
            )
            return {
                "catalog_version": version,
                "database": database_name,
                "metadata_path": metadata_result["path"],
                "metadata": metadata_result,
                "snapshots": records,
                "snapshot_ids": [
                    record["snapshot_id"] for record in records
                ],
                "ttl_seconds": ttl_seconds,
                "restore_manifest_path": str(written_manifest),
            }
        except Exception:
            for record in reversed(created):
                try:
                    self.snapshot_registry.delete(record.snapshot_id)
                except Exception:
                    log.exception(
                        "snapshots: cannot roll back snapshot %s",
                        record.snapshot_id,
                    )
            if metadata_result is not None:
                try:
                    Path(metadata_result["path"]).unlink(missing_ok=True)
                except OSError:
                    log.warning(
                        "snapshots: cannot remove failed backup metadata",
                        exc_info=True,
                    )
            raise
        finally:
            if lease_token is not None:
                try:
                    self.catalog.release_reader_lease(lease_token)
                except Exception:
                    log.exception(
                        "snapshots: cannot release full-backup reader lease"
                    )
            if paused:
                queue.resume()

    def finish_snapshot(
        self,
        snapshot_id: str,
        *,
        now: datetime | None = None,
    ) -> dict:
        """Mark the backup copy finished and arm the snapshot TTL."""
        self.assert_writable("snapshot lifecycle")
        return self.snapshot_registry.finish(
            snapshot_id,
            now=now,
        ).to_dict()

    def delete_snapshot(self, snapshot_id: str) -> dict:
        """Delete the snapshot folder and its lifecycle record."""
        self.assert_writable("snapshot lifecycle")
        return {
            "snapshot_id": snapshot_id,
            "deleted": self.snapshot_registry.delete(snapshot_id),
        }

    def purge_expired_snapshots(
        self,
        *,
        now: datetime | None = None,
    ) -> dict:
        """Delete finished snapshots whose TTL has expired."""
        self.assert_writable("snapshot lifecycle")
        deleted = self.snapshot_registry.purge_expired(now=now)
        return {"deleted": deleted, "count": len(deleted)}

    def list_snapshots(self) -> list[dict]:
        return [
            record.to_dict()
            for record in self.snapshot_registry.list()
        ]
