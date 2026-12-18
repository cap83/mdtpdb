import threading
import time
from types import SimpleNamespace

import pyarrow as pa

from mdtpdb.core.admission import AdmissionLimit
from mdtpdb.core.session.manager import SessionManager
from mdtpdb.protocols.flight_session_service import FlightSessionService


class _Worker:
    def __init__(self):
        self.session = SimpleNamespace(session_id="session-1", user="admin")

    def exec_sql(self, sql):
        self.last_sql = sql

    def get_schema_and_generator_raw(self):
        def generator():
            yield pa.record_batch({"value": [1]})

        return pa.schema([("value", pa.int64())]), generator()


class _Server:
    def __init__(self, manager, admission):
        self.session_manager = manager
        self.admission = admission
        self.metrics = None

    def user_must_change_password(self, user):
        return False

    def assign_session_resources(self, worker):
        return None


def test_query_start_waits_for_an_admission_slot():
    manager = SessionManager()
    admission = AdmissionLimit(1)
    worker = _Worker()
    manager.register(worker, "token")
    service = FlightSessionService(_Server(manager, admission))
    first = service.query_start("session-1", "token", "SELECT 1")

    second = {}
    errors = []

    def run_second():
        try:
            second["query"] = service.query_start(
                "session-1",
                "token",
                "SELECT 2",
            )
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run_second)
    thread.start()
    time.sleep(0.1)
    assert thread.is_alive()
    assert admission.snapshot()["waiting"] == 1

    assert service.query_next(
        "session-1",
        "token",
        first["ticket"],
    )["batch"] is not None
    assert service.query_next(
        "session-1",
        "token",
        first["ticket"],
    )["batch"] is None

    thread.join(timeout=2)
    assert not thread.is_alive()
    assert not errors
    assert "query" in second
    manager.remove("session-1")
    assert admission.snapshot()["active"] == 0
