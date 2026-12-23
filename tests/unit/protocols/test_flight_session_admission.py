import threading
import time
from types import SimpleNamespace

import pyarrow as pa
import pytest

from mdtpdb.protocols.flight import flight_session_service

from mdtpdb.runtime.admission import AdmissionLimit
from mdtpdb.session.manager import SessionManager
from mdtpdb.protocols.flight.flight_session_service import FlightSessionService


class _Worker:
    def __init__(self):
        self.session = SimpleNamespace(session_id="session-1", user="admin")

    def exec_sql(self, sql):
        self.last_sql = sql

    def start_result_slots(self):
        return {
            "kind": "slot",
            "slot": 0,
            "schema": pa.schema([("value", pa.int64())]),
        }

    def read_slot_schema(self, slot):
        return pa.schema([("value", pa.int64())])

    def next_result_slot(self):
        return None

    def release_slot(self, slot):
        return None

    def finish_result(self):
        return None


class _ReplayCatalog:
    def __init__(self, result):
        self.result = result
        self.claims = []
        self.released = []

    def claim_request(self, request_id, kind):
        self.claims.append((request_id, kind))
        return self.result

    def release_request(self, request_id):
        self.released.append(request_id)


class _Server:
    def __init__(self, manager, admission):
        self.session_manager = manager
        self.admission = admission
        self.metrics = None

    def user_must_change_password(self, user):
        return False

    def assign_session_resources(self, worker):
        return None


class _Catalog:
    def __init__(self):
        self.acquired = []
        self.released = []

    def acquire_reader_lease(self, version=None, owner=None):
        token = f"lease-{len(self.acquired) + 1}"
        self.acquired.append((token, version, owner))
        return {"token": token, "version": 7 if version is None else version}

    def release_reader_lease(self, token):
        self.released.append(token)
        return True


def test_query_ticket_reacquires_reader_lease_after_catalog_restart():
    manager = SessionManager()
    admission = AdmissionLimit(0)
    worker = _Worker()
    manager.register(worker, "token")
    server = _Server(manager, admission)
    server.catalog = _Catalog()
    service = FlightSessionService(server)

    result = service.query_start("session-1", "token", "SELECT 1")
    assert server.catalog.acquired[0][1] is None
    service.reacquire_reader_leases()
    assert server.catalog.acquired[-1][1] == 7

    assert service.query_next(
        "session-1",
        "token",
        result["ticket"],
    )["slot"] is None
    assert server.catalog.released[-1] == "lease-2"
    manager.remove("session-1")


def test_query_ticket_holds_and_releases_reader_lease():
    manager = SessionManager()
    admission = AdmissionLimit(0)
    worker = _Worker()
    manager.register(worker, "token")
    server = _Server(manager, admission)
    server.catalog = _Catalog()
    service = FlightSessionService(server)

    result = service.query_start("session-1", "token", "SELECT 1")
    assert server.catalog.acquired[0][1] is None
    assert server.catalog.released == []

    assert service.query_next(
        "session-1",
        "token",
        result["ticket"],
    )["slot"] is None
    assert server.catalog.released == ["lease-1"]
    manager.remove("session-1")


def test_ingest_begin_replays_a_committed_request():
    manager = SessionManager()
    worker = _Worker()
    manager.register(worker, "token")
    server = _Server(manager, AdmissionLimit(0))
    expected = {"rows": 2, "schema": "public", "table": "events"}
    server.catalog = _ReplayCatalog(expected)
    service = FlightSessionService(server)

    result = service.ingest_begin(
        {"request_id": "ingest-1", "table": "events"},
        "session-1",
        "token",
        pa.schema([("id", pa.int64())]),
    )

    assert result == {"already_applied": True, "result": expected}
    assert server.catalog.claims == [("ingest-1", "flight_ingest")]
    manager.remove("session-1")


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

    assert first["first_slot"] == 0
    assert service.query_release(
        "session-1",
        "token",
        first["ticket"],
        0,
    ) == {"released": True}
    assert service.query_next(
        "session-1",
        "token",
        first["ticket"],
    )["slot"] is None

    thread.join(timeout=2)
    assert not thread.is_alive()
    assert not errors
    assert "query" in second
    manager.remove("session-1")
    assert admission.snapshot()["active"] == 0


class _LoginWorker:
    def __init__(self, *args, **kwargs):
        self.session = SimpleNamespace(
            session_id=f"new-{kwargs.get('user')}",
            user=kwargs.get("user"),
            database=kwargs.get("database"),
            schema=kwargs.get("schema"),
        )


class _LoginServer:
    def __init__(self, manager, plan):
        self.session_manager = manager
        self.resource_manager = SimpleNamespace(plan=plan)
        self.metadata_service = SimpleNamespace(endpoint="inproc://metadata")
        self.sessions_dir = ".pytest_work"
        self.config = SimpleNamespace(
            s3=None,
            workers=SimpleNamespace(process_memory_mb=0),
            parquet=SimpleNamespace(compression="snappy"),
        )

    def users_configured(self):
        return False


def test_login_enforces_max_sessions_per_user(monkeypatch):
    monkeypatch.setattr(
        flight_session_service, "SQLSessionWorker", _LoginWorker
    )
    manager = SessionManager()
    for index in range(2):
        manager.register(
            SimpleNamespace(
                session=SimpleNamespace(
                    session_id=f"alice-{index}", user="alice"
                )
            ),
            f"token-{index}",
        )
    plan = SimpleNamespace(
        max_sessions=50,
        max_sessions_per_user=2,
        memory_per_session_bytes=256 * 1024 * 1024,
        threads_per_session=1,
    )
    service = FlightSessionService(_LoginServer(manager, plan))

    with pytest.raises(RuntimeError, match="too many sessions for user 'alice'"):
        service.login({"user": "alice", "password": "x"})

    result = service.login({"user": "bob", "password": "x"})
    assert result["session_id"] == "new-bob"
    assert manager.count_for_user("bob") == 1
