import os
import threading
import time
from types import SimpleNamespace

from mdtpdb.core.session.reaper import SessionReaper, cleanup_session_storage


class FakeWorker:
    def __init__(self, session_id, state="idle", started=True):
        self.session = SimpleNamespace(session_id=session_id)
        self.state = state
        self.started = started
        self.last_activity = time.monotonic()
        self.suspended = False

    def is_started(self):
        return self.started

    def status(self):
        return {"state": self.state}

    def suspend(self):
        self.suspended = True
        return True


class FakeFlightServer:
    def __init__(self, workers):
        self.lock = threading.Lock()
        self.workers = {worker.session.session_id: worker for worker in workers}


def test_sweep_suspends_idle_workers(tmp_path):
    idle = FakeWorker("idle-1")
    idle.last_activity = 0.0
    running = FakeWorker("running-1", state="running")
    reaper = SessionReaper(
        FakeFlightServer([idle, running]),
        tmp_path,
        idle_timeout_seconds=10,
    )

    reaper.sweep()

    assert idle.suspended is True
    assert running.suspended is False


def test_sweep_removes_orphan_dirs(tmp_path):
    active = FakeWorker("active-1")
    orphan = tmp_path / "orphan-1"
    orphan.mkdir()
    os.utime(orphan, (0, 0))
    reaper = SessionReaper(
        FakeFlightServer([active]),
        tmp_path,
        idle_timeout_seconds=3600,
        orphan_grace_seconds=0,
    )

    reaper.sweep()

    assert not orphan.exists()
    assert active.suspended is False


def test_reaper_thread_can_stop_and_join(tmp_path):
    reaper = SessionReaper(
        FakeFlightServer([]),
        tmp_path,
        idle_timeout_seconds=3600,
        interval_seconds=60,
    )
    reaper.start()
    reaper.stop()
    reaper.join(timeout=2)
    assert not reaper.is_alive()


def test_cleanup_session_storage_removes_everything(tmp_path):
    (tmp_path / "one").mkdir()
    (tmp_path / "file").write_text("x")

    removed = cleanup_session_storage(tmp_path)

    assert removed == 2
    assert list(tmp_path.iterdir()) == []
