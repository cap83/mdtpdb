import json
import os
import socket
import time

from mdtpdb.runtime.config import QueryLogConfig
from mdtpdb.runtime.query_log import QueryLogWriter, query_log_files


def _config(directory, **overrides):
    values = dict(
        enabled=True,
        directory=str(directory),
        retention_days=30,
        max_query_chars=65536,
        max_file_mb=64,
        queue_size=100,
        flush_interval_seconds=0.05,
    )
    values.update(overrides)
    return QueryLogConfig(**values)


def test_query_log_writer_redacts_and_flushes(tmp_path):
    writer = QueryLogWriter(_config(tmp_path), protocol="pg")
    writer.start()
    try:
        assert writer.record(
            sql="ALTER USER current_user WITH PASSWORD 'Secret123!'",
            user="admin",
            database="main",
            schema="public",
            session_id="s-1",
            client_ip="203.0.113.7",
            status="ok",
            code=None,
            error=None,
            started_at=time.time(),
            duration_seconds=0.125,
        )
    finally:
        writer.close()

    files = query_log_files(tmp_path)
    assert len(files) == 1
    rows = [
        json.loads(line)
        for line in files[0].read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert rows[0]["sql"] == "ALTER USER current_user WITH PASSWORD '***'"
    assert rows[0]["protocol"] == "pg"
    assert rows[0]["host"] == socket.gethostname()
    assert rows[0]["client_ip"] == "203.0.113.7"
    assert rows[0]["user_name"] == "admin"
    assert rows[0]["status"] == "ok"
    assert rows[0]["duration_ms"] == 125.0


def test_query_log_writer_prunes_old_files(tmp_path):
    old = tmp_path / "query-20200101-pg-1-0000.jsonl"
    old.write_text('{"old": true}\n', encoding="utf-8")
    old_time = time.time() - 2 * 86400
    os.utime(old, (old_time, old_time))

    writer = QueryLogWriter(
        _config(tmp_path, retention_days=1),
        protocol="pg",
    )
    writer.start()
    writer.close()

    assert not old.exists()
    assert query_log_files(tmp_path) == []


def test_query_log_writer_disabled_is_noop(tmp_path):
    writer = QueryLogWriter(
        _config(tmp_path / "logs", enabled=False),
        protocol="flight",
    )
    writer.start()
    assert writer.record(
        sql="SELECT 1",
        user="admin",
        database="main",
        schema="public",
        session_id="s-1",
        status="ok",
    ) is False
    writer.close()
    assert not (tmp_path / "logs").exists()


def test_query_log_writer_cancel_state(tmp_path):
    writer = QueryLogWriter(_config(tmp_path), protocol="flight")
    writer.start()
    writer.record(
        sql="SELECT slow()",
        user="admin",
        database="main",
        schema="public",
        session_id="s-1",
        status="error",
        code="57014",
    )
    writer.close()
    row = json.loads(
        query_log_files(tmp_path)[0]
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert row["status"] == "canceled"
    assert row["sqlstate"] == "57014"


def test_query_profile_writer_redacts_and_prunes(tmp_path):
    from mdtpdb.runtime.query_profile import (
        QueryProfileWriter,
        query_profile_files,
    )

    old = tmp_path / "profile-20200101-profiles-1-0000.jsonl"
    old.write_text('{"old": true}\n', encoding="utf-8")
    old_time = time.time() - 2 * 86400
    os.utime(old, (old_time, old_time))

    writer = QueryProfileWriter(
        _config(tmp_path, retention_days=1),
        protocol="profiles",
    )
    writer.start()
    try:
        assert writer.record(
            {
                "profile_id": "qp_1",
                "protocol": "pg",
                "statement_class": "SELECT",
                "status": "ok",
                "sql": "ALTER USER u WITH PASSWORD 'topsecret'",
                "stages": [
                    {"stage": "execute", "sequence": 0, "duration_ms": 1.2}
                ],
            }
        )
    finally:
        writer.close()

    files = query_profile_files(tmp_path)
    assert len(files) == 1
    rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert rows[0]["profile_id"] == "qp_1"
    assert "topsecret" not in rows[0]["sql"]
    assert "'***'" in rows[0]["sql"]
    assert rows[0]["stages"][0]["stage"] == "execute"
    assert not old.exists()


def test_query_profile_writer_sampling_disabled(tmp_path):
    from mdtpdb.runtime.config import ProfilingConfig
    from mdtpdb.runtime.query_profile import QueryProfileWriter

    config = ProfilingConfig(
        enabled=True,
        directory=str(tmp_path),
        retention_days=0,
        max_query_chars=1024,
        max_file_mb=1,
        queue_size=10,
        flush_interval_seconds=0.01,
        sample_rate=0.0,
        slow_threshold_ms=500.0,
        plan_mode="off",
    )
    writer = QueryProfileWriter(config)
    writer.start()
    try:
        assert writer.record({"profile_id": "qp_1", "protocol": "pg"}) is False
        stats = writer.stats()
        assert stats["sampled_out"] == 1
        assert stats["recorded"] == 0
    finally:
        writer.close()
    assert list(tmp_path.glob("profile-*.jsonl")) == []
