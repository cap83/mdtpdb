import queue
import threading
import time

import pyarrow.parquet as pq
import pytest

from mdtpdb.session.sql_session_worker import SQLSessionWorker
from mdtpdb.metadata_service import MetadataService, MetadataServiceClient


@pytest.fixture
def metadata_service(metadata_snapshot):
    service = MetadataService()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    client = MetadataServiceClient(service.endpoint, timeout_ms=5000, control_endpoint=service.control_endpoint)
    try:
        client.publish(metadata_snapshot, 1)
        yield service
    finally:
        # Wake serve_forever before closing the context from this thread.
        client.stop()
        client.close()
        thread.join(timeout=3)


@pytest.fixture
def worker(metadata_service, workdir):
    worker = SQLSessionWorker(
        metadata_service.endpoint,
        user="alice",
        database="main",
        schema="public",
        sessions_dir=str(workdir / "sessions"),
    )
    try:
        yield worker
    finally:
        worker.close()


def test_worker_zmq_command_reply(worker, workdir):
    final_path = workdir / "reply.parquet"
    rows, columns = worker.export_parquet(
        "select 1 as value",
        str(workdir / "reply.tmp.parquet"),
        str(final_path),
    )
    assert rows == 1
    assert columns == [
        {"name": "value", "data_type": "INTEGER", "nullable": True}
    ]
    assert pq.read_table(final_path).to_pylist() == [{"value": 1}]
    assert worker.status()["state"] == "idle"


def test_worker_zmq_empty_result_keeps_schema(worker):
    worker.exec_sql("select 1 as value where false")
    schema, stream = worker.get_schema_and_generator()
    assert schema.names == ["value"]
    # The stream is empty; close it by dropping the local reference.
    del stream


def test_worker_zmq_error_keeps_session_alive(worker):
    worker.exec_sql("select * from missing_table")
    with pytest.raises(RuntimeError, match="42P01"):
        worker.get_schema_and_generator()

    final_path = worker.session_dir / "after_error.parquet"
    rows, _columns = worker.export_parquet(
        "select 2 as value",
        str(worker.session_dir / "after_error.tmp.parquet"),
        str(final_path),
    )
    assert rows == 1
    assert pq.read_table(final_path).to_pylist() == [{"value": 2}]


def test_worker_export_writes_parquet(worker, workdir):
    temp_path = workdir / "result.tmp.parquet"
    final_path = workdir / "result.parquet"
    rows, _columns = worker.export_parquet(
        "select 1 as value",
        str(temp_path),
        str(final_path),
    )
    assert rows == 1
    assert final_path.exists()
    assert not temp_path.exists()
    assert pq.read_table(final_path).to_pylist() == [{"value": 1}]


def test_worker_suspend_and_resume(worker):
    assert worker.suspend() is True
    assert not worker.is_started()

    worker.ensure_started()
    final_path = worker.session_dir / "resumed.parquet"
    rows, _columns = worker.export_parquet(
        "select 3 as value",
        str(worker.session_dir / "resumed.tmp.parquet"),
        str(final_path),
    )
    assert rows == 1
    assert pq.read_table(final_path).to_pylist() == [{"value": 3}]


def test_worker_state_excludes_zmq_objects(worker):
    state = worker.__getstate__()
    for name in (
        "_zmq_context",
        "_command_socket",
        "_reply_socket",
        "_command_lock",
        "_reply_lock",
        "_fallback_replies",
    ):
        assert name not in state
    assert "worker" not in state

def test_worker_restarts_after_child_crash(worker):
    worker.worker.kill()
    worker.worker.join(timeout=5)
    assert not worker.is_started()

    final_path = worker.session_dir / "after_crash.parquet"
    rows, _columns = worker.export_parquet(
        "select 5 as value",
        str(worker.session_dir / "after_crash.tmp.parquet"),
        str(final_path),
    )
    assert rows == 1
    assert pq.read_table(final_path).to_pylist() == [{"value": 5}]


class _NoReplySocket:
    def poll(self, timeout, flags):
        time.sleep(0.001)
        return 0


class _DeadWorker:
    exitcode = -9

    def is_alive(self):
        return False

    def join(self, timeout=None):
        return None


def test_recv_reply_fails_fast_when_child_dies():
    worker = object.__new__(SQLSessionWorker)
    worker._reply_lock = threading.Lock()
    worker._fallback_replies = queue.Queue()
    worker._reply_socket = _NoReplySocket()
    worker.worker = _DeadWorker()

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="session worker exited unexpectedly"):
        worker._recv_reply()
    assert time.monotonic() - started < 1

def test_worker_session_setting_persists_across_resume(worker):
    result = worker.set_session_setting("TimeZone", "UTC")
    assert result["name"] == "TimeZone"
    assert result["value"] == "UTC"
    assert worker.session.session_settings["TimeZone"] == "UTC"

    assert worker.suspend() is True
    worker.ensure_started()
    assert worker.get_session_setting("TimeZone") == {
        "name": "TimeZone",
        "value": "UTC",
    }

    temp_path = worker.session_dir / "setting.tmp.parquet"
    final_path = worker.session_dir / "setting.parquet"
    rows, _columns = worker.export_parquet(
        "SELECT current_setting('TimeZone') AS tz",
        str(temp_path),
        str(final_path),
    )
    assert rows == 1
    assert pq.read_table(final_path).to_pylist() == [{"tz": "UTC"}]


def test_worker_is_duckdb_explain_setting_persists(worker):
    assert worker.get_session_setting("is_duckdb_explain") == {
        "name": "is_duckdb_explain",
        "value": "false",
    }
    result = worker.set_session_setting("is_duckdb_explain", "true")
    assert result == {
        "name": "is_duckdb_explain",
        "previous": "false",
        "value": "true",
    }
    assert worker.session.session_settings["is_duckdb_explain"] == "true"
    assert worker.suspend() is True
    worker.ensure_started()
    assert worker.get_session_setting("is_duckdb_explain") == {
        "name": "is_duckdb_explain",
        "value": "true",
    }


def test_worker_pragma_session_settings_persist(worker):
    worker.exec_sql("PRAGMA explain_output='ALL'")
    _schema, stream = worker.get_schema_and_generator_raw()
    list(stream)
    assert worker.session.session_settings["explain_output"] == "ALL"
    assert worker.get_session_setting("explain_output") == {
        "name": "explain_output",
        "value": "ALL",
    }

    worker.exec_sql("PRAGMA is_duckdb_explain='true'")
    _schema, stream = worker.get_schema_and_generator_raw()
    list(stream)
    assert worker.session.session_settings["is_duckdb_explain"] == "true"
    assert worker.get_session_setting("is_duckdb_explain") == {
        "name": "is_duckdb_explain",
        "value": "true",
    }

    assert worker.suspend() is True
    worker.ensure_started()
    assert worker.get_session_setting("explain_output") == {
        "name": "explain_output",
        "value": "ALL",
    }
    assert worker.get_session_setting("is_duckdb_explain") == {
        "name": "is_duckdb_explain",
        "value": "true",
    }


def test_worker_reports_waiting_for_client_on_suspended_result(worker):
    worker.exec_sql("SELECT i FROM range(1000000) AS t(i)")
    first = worker.start_result_slots()
    assert first["kind"] == "slot"

    deadline = time.monotonic() + 10
    status = worker.status()
    while time.monotonic() < deadline:
        status = worker.status()
        if status["waiting_for_client"]:
            break
        time.sleep(0.05)
    assert status["waiting_for_client"] is True
    assert status["waiting_for_client_seconds"] >= 0

    worker.abort_query()
    status = worker.status()
    assert status["state"] == "idle"
    assert status["waiting_for_client"] is False
