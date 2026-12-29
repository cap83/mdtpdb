# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Cooperative cancellation helpers for DML worker DuckDB queries."""

from __future__ import annotations

import threading
from contextlib import contextmanager


class DmlCancelled(RuntimeError):
    """The coordinator requested cancellation of a DML worker job."""


@contextmanager
def watch_cancellation(connection, cancel_event):
    """Interrupt a DuckDB connection when the shared cancel event is set."""
    if cancel_event is None:
        yield
        return
    stop = threading.Event()

    def watcher() -> None:
        while not stop.wait(0.2):
            if cancel_event.is_set():
                try:
                    connection.interrupt()
                except Exception:
                    pass
                return

    thread = threading.Thread(
        target=watcher,
        name="mdtpdb-dml-cancel",
        daemon=True,
    )
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1.0)
