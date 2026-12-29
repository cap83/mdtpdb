# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-side folder snapshot entrypoint and TTL cleanup.

This is the first barrier layer: pause the DML scheduler, wait for active
DML jobs to finish, take the hardlink snapshot, then resume. Ingestion,
compaction and catalog DDL are not gated by this mixin yet; those write paths
must be added before this is a complete server-wide snapshot barrier.
"""

from __future__ import annotations

import threading
from datetime import datetime

from mdtpdb.runtime.logger import log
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

    def finish_snapshot(
        self,
        snapshot_id: str,
        *,
        now: datetime | None = None,
    ) -> dict:
        """Mark the backup copy finished and arm the snapshot TTL."""
        return self.snapshot_registry.finish(
            snapshot_id,
            now=now,
        ).to_dict()

    def delete_snapshot(self, snapshot_id: str) -> dict:
        """Delete the snapshot folder and its lifecycle record."""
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
        deleted = self.snapshot_registry.purge_expired(now=now)
        return {"deleted": deleted, "count": len(deleted)}

    def list_snapshots(self) -> list[dict]:
        return [
            record.to_dict()
            for record in self.snapshot_registry.list()
        ]
