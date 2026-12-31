# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Session shutdown must keep its profile queue alive until the child stops."""

from __future__ import annotations

from types import SimpleNamespace

from mdtpdb.session.sql_session_worker import SQLSessionWorker


class _FakeProcess:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    def join(self, timeout=None) -> None:
        self.calls.append("join")
        self.alive = False

    def terminate(self) -> None:
        self.calls.append("terminate")

    def kill(self) -> None:
        self.calls.append("kill")


def test_stop_process_stops_child_before_setting_profile_queue(monkeypatch):
    calls: list[str] = []
    worker = object.__new__(SQLSessionWorker)
    worker.worker = _FakeProcess(calls)
    worker.cancel_event = SimpleNamespace(set=lambda: calls.append("cancel"))
    worker.pending = {}
    worker._job = None
    worker.shm = None
    worker.empty_queue = None
    monkeypatch.setattr(
        worker, "_send_command", lambda command: calls.append("send-stop")
    )
    monkeypatch.setattr(
        worker,
        "_stop_profile_thread",
        lambda: calls.append("stop-profile-thread"),
    )

    worker._stop_process()

    # The child can still be unpickling the profile queue after start().
    # Dropping the parent's reference (and unlinking its semaphores) before
    # the child has stopped causes SemLock FileNotFoundError on Linux.
    assert calls.index("join") < calls.index("stop-profile-thread")
