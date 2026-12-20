# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Parent-death watchdog for spawned worker processes."""

from __future__ import annotations

import multiprocessing as mp
import os
import threading
import time


def start_parent_watchdog(interval_seconds: float = 2.0) -> None:
    """Exit this worker when its spawning parent is gone.

    ``daemon=True`` does not guarantee cleanup when the parent is killed
    abruptly (especially on Windows). A worker that outlives the coordinator
    can hold memory, catalog handles and temp files indefinitely; this
    watchdog makes the worker self-terminate shortly after its parent dies.
    """
    parent = mp.parent_process()
    if parent is None:
        return

    def watch() -> None:
        while True:
            time.sleep(interval_seconds)
            try:
                if not parent.is_alive():
                    break
            except Exception:
                break
        os._exit(0)

    threading.Thread(
        target=watch,
        name="mdtpdb-parent-watchdog",
        daemon=True,
    ).start()
