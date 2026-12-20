# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Idle session reaper and orphaned session-database cleanup.

A session process is closed after `idle_timeout_seconds` without queries; the
per-session DuckDB file stays on disk and is reopened on the next query.
Directories left behind by crashed sessions are removed after a grace period.
"""

import shutil
import threading
import time
from pathlib import Path

from mdtpdb.runtime.logger import log


def cleanup_session_storage(directory) -> int:
    """Remove all session databases (called on server start)."""
    root = Path(directory)
    if not root.exists():
        return 0

    removed = 0
    for entry in root.iterdir():
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
        except OSError:
            log.warning("sessions: cannot remove '%s'", entry)

    return removed


class SessionReaper(threading.Thread):
    """Suspend idle sessions and clean up orphaned session directories."""

    def __init__(
        self,
        session_manager,
        sessions_dir,
        idle_timeout_seconds: int,
        interval_seconds: int = 30,
        orphan_grace_seconds: int = 3600,
    ) -> None:
        super().__init__(name="mdtpdb-session-reaper", daemon=True)

        self.session_manager = session_manager
        self.sessions_dir = Path(sessions_dir)
        self.idle_timeout_seconds = idle_timeout_seconds
        self.interval_seconds = interval_seconds
        self.orphan_grace_seconds = orphan_grace_seconds
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                self.sweep()
            except Exception:
                log.exception("sessions: reaper sweep failed")

    def sweep(self) -> None:
        with self.session_manager.lock:
            workers = list(self.session_manager.workers.values())

        if self.idle_timeout_seconds > 0:
            now = time.monotonic()
            for worker in workers:
                if not worker.is_started():
                    continue
                if worker.status()["state"] != "idle":
                    continue
                if now - worker.last_activity < self.idle_timeout_seconds:
                    continue

                if worker.suspend():
                    log.info(
                        "sessions: suspended idle session %s",
                        worker.session.session_id,
                    )

        self._cleanup_orphans({worker.session.session_id for worker in workers})

    def _cleanup_orphans(self, active: set[str]) -> None:
        if not self.sessions_dir.exists():
            return

        now = time.time()
        for entry in self.sessions_dir.iterdir():
            if entry.name in active or not entry.is_dir():
                continue

            try:
                age = now - entry.stat().st_mtime
            except OSError:
                continue

            if age < self.orphan_grace_seconds:
                continue

            shutil.rmtree(entry, ignore_errors=True)
            log.info("sessions: removed orphaned session dir %s", entry.name)
