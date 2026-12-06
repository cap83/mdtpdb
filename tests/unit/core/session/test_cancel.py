import threading
import time
from types import SimpleNamespace

from mdtpdb.core.session import sql_session_worker as module
from mdtpdb.core.session.sql_session_worker import SQLSessionWorker


class ReadyQueue:
    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


class CancelEvent:
    def __init__(self):
        self.value = False

    def set(self):
        self.value = True

    def clear(self):
        self.value = False


def fake_worker(state):
    worker = object.__new__(SQLSessionWorker)
    worker.session = SimpleNamespace(session_id="session-1")
    worker._status_lock = threading.Lock()
    worker._lifecycle_lock = threading.RLock()
    worker.cancel_event = CancelEvent()
    worker.state = state
    worker.current_query = "select 1"
    worker.current_query_started_at = time.time()
    worker.last_activity = time.monotonic()
    worker.ready_queue = ReadyQueue()
    worker.stopped = False

    def stop():
        worker.stopped = True

    worker._stop_process = stop
    return worker


def test_cancel_is_noop_when_idle():
    worker = fake_worker("idle")

    worker.cancel()

    assert not worker.stopped
    assert worker.ready_queue.items == []


def test_cancel_force_kills_stuck_query(monkeypatch):
    worker = fake_worker("running")
    monkeypatch.setattr(module, "CANCEL_GRACE_SECONDS", 0.01)
    monkeypatch.setattr(module, "CANCEL_POLL_SECONDS", 0.001)

    worker.cancel()

    assert worker.stopped
    assert worker.state == "idle"
    assert worker.current_query is None
    assert worker.ready_queue.items == [
        ("error", "57014: canceling statement due to user request")
    ]
