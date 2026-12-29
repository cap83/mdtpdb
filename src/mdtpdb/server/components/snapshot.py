# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-side folder snapshot entrypoint.

This is the first barrier layer: pause the DML scheduler, wait for active
DML jobs to finish, take the hardlink snapshot, then resume. Ingestion,
compaction and catalog DDL are not gated by this mixin yet; those write paths
must be added before this is a complete server-wide snapshot barrier.
"""

from __future__ import annotations

from mdtpdb.storage.files.folder_snapshot import (
    snapshot_folder as _snapshot_folder,
)


class ServerSnapshotMixin:
    """Server mixin for taking a folder snapshot behind a DML pause."""

    def snapshot_folder(
        self,
        folder: str,
        target: str | None = None,
        *,
        timeout: float | None = None,
    ) -> dict:
        """Snapshot one folder, waiting for active DML jobs first.

        New DML submissions remain in the durable queue while the scheduler is
        paused; they are not applied until the snapshot is complete and the
        scheduler resumes.
        """
        queue = getattr(self, "dml_queue", None)
        paused = False
        if queue is not None:
            queue.pause(timeout=timeout)
            paused = True
        try:
            return _snapshot_folder(folder, target).to_dict()
        finally:
            if paused:
                queue.resume()
