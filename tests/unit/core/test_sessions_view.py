from datetime import datetime

import pyarrow as pa

from mdtpdb.core.proc_io import process_io
from mdtpdb.core.sessions_view import (
    execute_system_query,
    is_system_query,
    metrics_table,
    sessions_table,
)


def _session_row(**overrides):
    row = {
        "session_id": "s1",
        "user_name": "alice",
        "database_name": "analytics",
        "schema_name": "public",
        "client": "127.0.0.1:5000",
        "started_at": datetime(2026, 1, 1, 12, 0, 0),
        "state": "idle",
        "current_query": None,
        "last_query": "select 1",
        "queries": 3,
        "memory_limit_bytes": 1024,
        "threads": 2,
        "resource_mode": "share",
        "requested_memory_bytes": None,
        "requested_threads": None,
        "current_query_started_at": None,
        "locked_by": None,
        "blocked_by": None,
        "lock_state": None,
    }
    row.update(overrides)
    return row


def _resources_row():
    return {
        "total_memory_bytes": 8 * 1024**3,
        "total_memory_human": "8.0 GiB",
        "total_cpus": 8,
        "max_sessions": 8,
        "resource_shares": 5,
        "memory_per_share_bytes": 1024**3,
        "memory_per_share_human": "1.0 GiB",
        "threads_per_share": 2,
        "default_memory_bytes": 6 * 1024**3,
        "default_memory_human": "6.0 GiB",
        "default_threads": 8,
        "active_sessions": 2,
        "active_queries": 1,
    }


def test_detects_system_queries():
    assert is_system_query("select * from mdtpdb.sessions")
    assert is_system_query("select * from mdtpdb.session_metrics")
    assert is_system_query("select * from mdtpdb.resources")
    assert is_system_query(
        "select s.session_id from mdtpdb.sessions s "
        "join mdtpdb.session_metrics m using (session_id)"
    )

    assert not is_system_query("select * from events")
    assert not is_system_query("select * from public.sessions")
    assert not is_system_query("select 1")


def test_empty_tables_keep_schema():
    sessions = sessions_table([])
    metrics = metrics_table([])

    assert sessions.num_rows == 0
    assert "session_id" in sessions.column_names
    assert sessions.schema.field("started_at").type == pa.timestamp("us")
    assert sessions.schema.field("memory_limit_bytes").type == pa.int64()
    assert sessions.schema.field("threads").type == pa.int64()
    assert sessions.schema.field("resource_mode").type == pa.string()
    assert sessions.schema.field("locked_by").type == pa.string()
    assert sessions.schema.field("blocked_by").type == pa.string()
    assert sessions.schema.field("lock_state").type == pa.string()

    assert metrics.num_rows == 0
    assert metrics.schema.field("read_bytes").type == pa.int64()


def test_system_query_joins_sessions_and_metrics():
    metrics = [
        {
            "session_id": "s1",
            "read_bytes": 1024,
            "write_bytes": 0,
            "read_ops": 2,
            "write_ops": 0,
        }
    ]

    table = execute_system_query(
        "select s.user_name, m.read_bytes from mdtpdb.sessions s "
        "join mdtpdb.session_metrics m using (session_id)",
        [_session_row()],
        metrics,
        [_resources_row()],
    )

    assert table.to_pylist() == [{"user_name": "alice", "read_bytes": 1024}]


def test_system_query_filters_by_state():
    sessions = [
        _session_row(
            state="running",
            current_query="select * from events",
            current_query_started_at=datetime(2026, 1, 1, 12, 0, 1),
        )
    ]

    table = execute_system_query(
        "select session_id, current_query from mdtpdb.sessions "
        "where state = 'running'",
        sessions,
        [],
        [_resources_row()],
    )

    assert table.to_pylist() == [
        {"session_id": "s1", "current_query": "select * from events"}
    ]


def test_system_query_reads_resources():
    table = execute_system_query(
        "select resource_shares, active_queries, "
        "memory_per_share_human from mdtpdb.resources",
        [],
        [],
        [_resources_row()],
    )

    assert table.to_pylist() == [
        {
            "resource_shares": 5,
            "active_queries": 1,
            "memory_per_share_human": "1.0 GiB",
        }
    ]


def test_process_io_shape():
    stats = process_io()

    if stats is None:  # unsupported platform
        return

    assert set(stats) == {"read_bytes", "write_bytes", "read_ops", "write_ops"}
    assert all(isinstance(value, int) for value in stats.values())


def test_system_query_exposes_lock_fields():
    sessions = [
        _session_row(
            session_id="s1",
            state="running",
            current_query="create table t",
            locked_by="s1",
            lock_state="holding",
        ),
        _session_row(
            session_id="s2",
            user_name="bob",
            state="running",
            current_query="drop table t",
            locked_by="s1",
            blocked_by="s1",
            lock_state="waiting",
        ),
    ]

    table = execute_system_query(
        "select session_id, locked_by, blocked_by, lock_state "
        "from mdtpdb.sessions order by session_id",
        sessions,
        [],
        [_resources_row()],
    )

    assert table.to_pylist() == [
        {
            "session_id": "s1",
            "locked_by": "s1",
            "blocked_by": None,
            "lock_state": "holding",
        },
        {
            "session_id": "s2",
            "locked_by": "s1",
            "blocked_by": "s1",
            "lock_state": "waiting",
        },
    ]
