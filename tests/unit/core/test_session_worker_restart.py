import threading
import time

from mdtpdb.session.sql_session_worker import SQLSessionWorker


def test_close_after_killed_and_restarted_worker_does_not_deadlock(tmp_path):
    worker = SQLSessionWorker(
        "tcp://127.0.0.1:1",
        user="admin",
        database="main",
        sessions_dir=str(tmp_path),
    )
    errors = []
    closed = threading.Event()

    def close_worker():
        try:
            worker.close()
        except BaseException as exc:
            errors.append(exc)
        finally:
            closed.set()

    try:
        # Let the child reach its cancel-watcher wait loop before killing it.
        time.sleep(0.3)
        worker.worker.kill()
        worker.worker.join(timeout=5)
        assert not worker.worker.is_alive()

        worker.ensure_started()
        assert worker.worker.is_alive()
        time.sleep(0.3)

        thread = threading.Thread(target=close_worker, daemon=True)
        thread.start()
        assert closed.wait(timeout=8), "session worker close deadlocked"
        assert not errors
    finally:
        worker_process = worker.worker
        if worker_process is not None and worker_process.is_alive():
            worker_process.kill()
            worker_process.join(timeout=5)
