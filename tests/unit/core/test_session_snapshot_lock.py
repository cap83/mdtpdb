import threading
from datetime import datetime
from types import SimpleNamespace

from mdtpdb.server import MdtpServer


def _status(session_id, user):
    return {
        "session_id": session_id,
        "user_name": user,
        "database_name": "main",
        "schema_name": "public",
        "client": "127.0.0.1:5000",
        "started_at": datetime(2026, 1, 1, 12, 0, 0),
        "state": "running",
        "current_query": "create table t",
        "last_query": "select 1",
        "queries": 1,
        "memory_limit_bytes": 1024,
        "threads": 1,
        "resource_mode": "share",
        "requested_memory_bytes": None,
        "requested_threads": None,
        "current_query_started_at": datetime(2026, 1, 1, 12, 0, 1),
        "pid": 1,
        "cpu_seconds": 0.1,
        "memory_bytes": 1024,
        "query_read_bytes": 0,
        "query_write_bytes": 0,
        "query_read_ops": 0,
        "query_write_ops": 0,
        "io": {
            "read_bytes": 0,
            "write_bytes": 0,
            "read_ops": 0,
            "write_ops": 0,
        },
    }


class _Worker:
    def __init__(self, status):
        self._status = status

    def status(self):
        return dict(self._status)


def test_sessions_snapshot_exposes_lock_owner_and_waiter():
    workers = {
        "s1": _Worker(_status("s1", "alice")),
        "s2": _Worker(_status("s2", "bob")),
    }
    flight = SimpleNamespace(lock=threading.Lock(), workers=workers)
    server = object.__new__(MdtpServer)
    server.flight_server = flight
    server.catalog = SimpleNamespace(
        lock_snapshot=lambda: {
            "owner": {
                "session_id": "s1",
                "user": "alice",
                "query": "create table t",
            },
            "waiters": [
                {
                    "session_id": "s2",
                    "user": "bob",
                    "query": "drop table t",
                }
            ],
        }
    )

    rows, _ = server.sessions_snapshot()

    by_id = {row["session_id"]: row for row in rows}
    assert by_id["s1"]["locked_by"] == "s1"
    assert by_id["s1"]["blocked_by"] is None
    assert by_id["s1"]["lock_state"] == "holding"
    assert by_id["s2"]["locked_by"] == "s1"
    assert by_id["s2"]["blocked_by"] == "s1"
    assert by_id["s2"]["lock_state"] == "waiting"
