import threading
import time

from mdtpdb.catalog.api.lock import CatalogLock, metadata_actor


def test_lock_reports_owner_and_waiter():
    lock = CatalogLock()
    acquired = threading.Event()
    release = threading.Event()

    def contender():
        with metadata_actor(
            session_id="s2",
            user="bob",
            query="drop table t",
        ):
            with lock:
                acquired.set()
                release.wait(timeout=2)

    with metadata_actor(
        session_id="s1",
        user="alice",
        query="create table t",
    ):
        with lock:
            thread = threading.Thread(target=contender)
            thread.start()
            snapshot = lock.snapshot()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                snapshot = lock.snapshot()
                if snapshot["waiters"]:
                    break
                time.sleep(0.01)

            assert snapshot["owner"]["session_id"] == "s1"
            assert snapshot["owner"]["user"] == "alice"
            assert snapshot["waiters"][0]["session_id"] == "s2"
            assert snapshot["waiters"][0]["user"] == "bob"

    assert acquired.wait(timeout=2)
    release.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert lock.snapshot() == {"owner": None, "waiters": []}
