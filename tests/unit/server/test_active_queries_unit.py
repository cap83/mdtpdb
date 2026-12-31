"""Running permanent DML jobs must appear in mdp.active_queries."""

from datetime import datetime, timezone
from types import SimpleNamespace

from mdtpdb.server.components.sessions import ServerSessionMixin


class _Queue:
    def __init__(self, rows):
        self.rows = rows

    def active_queries(self):
        return self.rows


class _Server(ServerSessionMixin):
    def __init__(self, rows):
        self.dml_queue = _Queue(rows)

    def sessions_snapshot(self, user=None):
        return [], []

    def is_superuser(self, user):
        return user == "admin"


def _job(user, operation_id, query):
    return {
        "operation_id": operation_id,
        "kind": "delete",
        "database": "bigdata",
        "schema": "public",
        "table": "events_facts",
        "user": user,
        "status": "running",
        "sql": query,
        "enqueued_at": datetime.now(timezone.utc),
        "started_at": datetime.now(timezone.utc),
    }


def test_active_queries_includes_running_dml_jobs():
    server = _Server(
        [
            _job(
                "alice",
                "dml_1",
                "DELETE FROM public.events_facts WHERE user_id = 7",
            )
        ]
    )
    rows = server.active_queries_snapshot("admin")
    assert len(rows) == 1
    assert rows[0]["operation_id"] == "dml_1"
    assert rows[0]["kind"] == "delete"
    assert rows[0]["table_name"] == "events_facts"
    assert rows[0]["query"] == (
        "DELETE FROM public.events_facts WHERE user_id = 7"
    )
    assert rows[0]["client"] == "dml-worker"
    assert rows[0]["state"] == "running"


def test_active_queries_filters_dml_for_regular_user():
    server = _Server(
        [
            _job("alice", "dml_1", "DELETE FROM public.a WHERE id = 1"),
            _job("bob", "dml_2", "DELETE FROM public.b WHERE id = 1"),
        ]
    )
    rows = server.active_queries_snapshot("alice")
    assert [row["operation_id"] for row in rows] == ["dml_1"]
