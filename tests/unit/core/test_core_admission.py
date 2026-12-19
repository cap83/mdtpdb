import threading
import time

import pytest

from mdtpdb.runtime.admission import AdmissionLimit


def test_admission_limit_blocks_until_release():
    admission = AdmissionLimit(1)
    admission.acquire()
    entered = threading.Event()
    completed = threading.Event()
    errors = []

    def contender():
        entered.set()
        try:
            admission.acquire()
            admission.release()
        except Exception as exc:
            errors.append(exc)
        finally:
            completed.set()

    thread = threading.Thread(target=contender)
    thread.start()
    assert entered.wait(1)
    time.sleep(0.1)
    assert not completed.is_set()
    assert admission.snapshot()["waiting"] == 1

    admission.release()
    thread.join(timeout=2)
    assert completed.is_set()
    assert not errors
    assert admission.snapshot() == {
        "limit": 1,
        "active": 0,
        "waiting": 0,
        "closed": False,
    }


def test_admission_close_wakes_waiters_with_error():
    admission = AdmissionLimit(1)
    admission.acquire()
    errors = []

    def contender():
        try:
            admission.acquire()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=contender)
    thread.start()
    time.sleep(0.1)
    admission.close()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    with pytest.raises(RuntimeError, match="closed"):
        admission.acquire()


def test_admission_disabled_is_a_noop():
    admission = AdmissionLimit(0)
    admission.acquire()
    admission.acquire()
    admission.release()
    assert admission.snapshot()["limit"] == 0
