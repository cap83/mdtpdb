"""Durable DML ingress WAL and bounded queue behaviour."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from mdtpdb.dml.scheduler.queue import DmlQueue, DmlSpec, DmlWal, DmlWalError
from mdtpdb.sql.rewrite import RewriteError


def _spec(sql: str = "INSERT INTO public.t VALUES (1)") -> DmlSpec:
    return DmlSpec(
        kind="insert",
        sql=sql,
        database="main",
        schema="public",
        table="t",
        parts=["main", "public", "t"],
    )


def test_wal_survives_until_queue_run(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal")
    first = DmlQueue(lambda job: 1, wal=wal, maxsize=2)
    job = first.submit(_spec(), "alice")

    assert wal.pending()[0]["operation_id"] == job.operation_id


def test_queue_recovers_pending_job_from_wal(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal")
    first = DmlQueue(lambda job: 1, wal=wal, maxsize=2)
    job = first.submit(_spec(), "alice")

    executed = []
    second = DmlQueue(
        lambda recovered: executed.append(recovered.operation_id) or 1,
        wal=wal,
        maxsize=2,
    )
    second.start()
    try:
        assert second.recover(lambda record: _spec(record["sql"])) == 1
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = next(
                (
                    candidate
                    for candidate in second.snapshot()
                    if candidate["operation_id"] == job.operation_id
                ),
                None,
            )
            if row is not None and row["status"] == "succeeded":
                break
            time.sleep(0.01)
        assert executed == [job.operation_id]
        assert row["status"] == "succeeded"
        assert wal.pending() == []
    finally:
        second.stop()


def test_active_queries_lists_running_job_sql():
    entered = threading.Event()
    release = threading.Event()

    def execute(job):
        entered.set()
        release.wait(5)
        return 1

    dml = DmlQueue(execute, maxsize=4)
    dml.start()
    try:
        spec = _spec("DELETE FROM public.t WHERE id = 7")
        spec.kind = "delete"
        job = dml.submit(spec, "alice")
        assert entered.wait(2)
        rows = dml.active_queries()
        assert len(rows) == 1
        assert rows[0]["operation_id"] == job.operation_id
        assert rows[0]["kind"] == "delete"
        assert rows[0]["sql"] == "DELETE FROM public.t WHERE id = 7"
        assert rows[0]["user"] == "alice"
    finally:
        release.set()
        dml.stop()


def test_queue_blocks_submit_when_full(tmp_path):
    release = threading.Event()
    entered = threading.Event()

    def execute(job):
        entered.set()
        release.wait(5)
        return 1

    dml = DmlQueue(execute, maxsize=1)
    dml.start()
    try:
        dml.submit(_spec("INSERT INTO public.t VALUES (1)"), "alice")
        assert entered.wait(2)
        # Worker is busy; the queue now has one slot.
        dml.submit(_spec("INSERT INTO public.t VALUES (2)"), "alice")

        third_done = threading.Event()

        def submit_third():
            dml.submit(_spec("INSERT INTO public.t VALUES (3)"), "alice")
            third_done.set()

        thread = threading.Thread(target=submit_third)
        thread.start()
        time.sleep(0.1)
        assert not third_done.is_set(), "third submit must block on full queue"
        release.set()
        thread.join(timeout=5)
        assert third_done.is_set()
    finally:
        release.set()
        dml.stop()


def test_queue_batches_consecutive_inserts():
    batches = []
    dml = DmlQueue(
        lambda job: 1,
        batch_execute=lambda jobs: batches.append(list(jobs)) or [1] * len(jobs),
        insert_batch_max=10,
    )
    dml.submit(_spec("INSERT INTO public.t VALUES (1)"), "alice")
    dml.submit(_spec("INSERT INTO public.t VALUES (2)"), "alice")
    update = _spec("UPDATE public.t SET id = 3")
    update.kind = "update"
    dml.submit(update, "alice")
    dml.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if len(batches) == 1 and any(
                row["status"] == "succeeded" for row in dml.snapshot()
            ):
                break
            time.sleep(0.01)
        assert len(batches) == 1
        assert len(batches[0]) == 2
        assert all(job.spec.kind == "insert" for job in batches[0])
    finally:
        dml.stop()


def test_reset_waits_for_active_job_and_cancels_queued(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal")
    release = threading.Event()
    started = threading.Event()

    def execute(job):
        started.set()
        assert release.wait(5)
        return 1

    dml = DmlQueue(execute, wal=wal, maxsize=2)
    dml.start()
    try:
        first = dml.submit(_spec("INSERT INTO public.t VALUES (1)"), "alice")
        assert started.wait(2)
        second = dml.submit(_spec("INSERT INTO public.t VALUES (2)"), "alice")

        result = {}

        def reset():
            result.update(dml.reset_wal(timeout=5))

        thread = threading.Thread(target=reset)
        thread.start()
        time.sleep(0.1)
        assert thread.is_alive(), "reset must wait for the active job"
        release.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result["canceled_jobs"] == 1
        assert first.status == "succeeded"
        assert second.status == "failed"
        assert second.error_code == "55000"

        third = dml.submit(_spec("INSERT INTO public.t VALUES (3)"), "alice")
        assert third.wait(5)
        assert third.status == "succeeded"
    finally:
        release.set()
        dml.stop()


def test_reset_archives_pending_wal(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal")
    dml = DmlQueue(lambda job: 1, wal=wal, maxsize=2)
    job = dml.submit(_spec(), "alice")

    result = dml.reset_wal()

    assert result["canceled_jobs"] == 1
    assert job.status == "failed"
    assert job.error_code == "55000"
    assert result["archived_path"] is not None
    assert Path(result["archived_path"]).exists()
    assert wal.pending() == []

def _table_spec(table: str, sql: str | None = None) -> DmlSpec:
    return DmlSpec(
        kind="insert",
        sql=sql or f"INSERT INTO public.{table} VALUES (1)",
        database="main",
        schema="public",
        table=table,
        parts=["main", "public", table],
    )


def test_different_tables_run_in_parallel():
    release = threading.Event()
    both = threading.Event()
    active = set()
    lock = threading.Lock()

    def execute(job):
        with lock:
            active.add(job.spec.table)
            if len(active) == 2:
                both.set()
        release.wait(5)
        return 1

    dml = DmlQueue(execute, max_parallel_workers=2)
    dml.start()
    try:
        dml.submit(_table_spec("t1"), "alice")
        dml.submit(_table_spec("t2"), "alice")
        assert both.wait(2), "different tables should run concurrently"
    finally:
        release.set()
        dml.stop()


def test_max_parallel_workers_caps_table_workers():
    release = threading.Event()
    first_started = threading.Event()
    active = 0
    peak = 0
    lock = threading.Lock()

    def execute(job):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            first_started.set()
        release.wait(5)
        with lock:
            active -= 1
        return 1

    dml = DmlQueue(execute, max_parallel_workers=1)
    dml.start()
    try:
        first = dml.submit(_table_spec("t1"), "alice")
        assert first_started.wait(2)
        second = dml.submit(_table_spec("t2"), "alice")
        time.sleep(0.1)
        assert peak == 1
        release.set()
        assert first.wait(5)
        assert second.wait(5)
    finally:
        release.set()
        dml.stop()

def test_wal_completion_errors_are_observable(tmp_path):
    class _BrokenWal:
        def __init__(self):
            self.path = tmp_path / "dml.wal"

        def append_enqueue(self, job):
            return None

        def append_done(self, job):
            raise DmlWalError("done fsync failed")

        def compact(self):
            raise DmlWalError("compact failed")

        def close(self):
            return None

    dml = DmlQueue(lambda job: 1, wal=_BrokenWal(), maxsize=2)
    dml.start()
    try:
        job = dml.submit(_spec(), "alice")
        assert job.wait(5)
        assert job.status == "succeeded"
        status = dml.wal_status()
        assert status["wal_enabled"] is True
        assert status["error_count"] == 2
        assert status["last_phase"] == "compact"
        assert "compact failed" in status["last_error"]
        assert status["last_operation_id"] is None
    finally:
        dml.stop()


def test_wal_rejects_future_version_and_truncation(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal")
    DmlQueue(lambda job: 1, wal=wal, maxsize=2).submit(_spec(), "alice")
    original = wal.path.read_bytes()

    future = bytearray(original)
    future[8] = wal.VERSION + 1
    wal.path.write_bytes(future)
    with pytest.raises(DmlWalError, match="unsupported DML WAL record"):
        wal.pending()

    wal.path.write_bytes(original[:10])
    with pytest.raises(DmlWalError, match="truncated DML WAL header"):
        wal.pending()


def test_wal_is_binary_v2(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal")
    job = DmlQueue(lambda item: 1, wal=wal, maxsize=2).submit(
        _spec(), "alice"
    )

    raw = (tmp_path / "dml.wal").read_bytes()
    assert raw.startswith(b"MDPDML2\x00")
    assert b"INSERT INTO public.t" in raw
    assert wal.pending()[0]["operation_id"] == job.operation_id


def test_wal_rejects_old_json_format(tmp_path):
    path = tmp_path / "dml.wal"
    path.write_text('{"data": {}, "crc": "x"}\n', encoding="utf-8")
    wal = DmlWal(path)
    try:
        with pytest.raises(DmlWalError, match="binary v2 expected"):
            wal.pending()
    finally:
        wal.close()


def test_wal_group_fsync_roundtrip(tmp_path):
    wal = DmlWal(tmp_path / "dml.wal", group_fsync=True)
    dml = DmlQueue(lambda job: 1, wal=wal, maxsize=10)
    dml.start()
    try:
        jobs = [
            dml.submit(_spec(f"INSERT INTO public.t VALUES ({index})"), "alice")
            for index in range(4)
        ]
        for job in jobs:
            assert job.wait(5)
            assert job.status == "succeeded"
        assert wal.pending() == []
    finally:
        dml.stop()
        wal.close()

def test_group_fsync_respects_record_limit(tmp_path):
    wal = DmlWal(
        tmp_path / "dml.wal",
        group_fsync=True,
        group_fsync_window_ms=50,
        group_fsync_max_records=2,
    )
    dml = DmlQueue(lambda job: 1, wal=wal, maxsize=10)
    dml.start()
    try:
        jobs = [
            dml.submit(_spec(f"INSERT INTO public.t VALUES ({index})"), "alice")
            for index in range(6)
        ]
        for job in jobs:
            assert job.wait(5)
            assert job.status == "succeeded"
        assert wal.pending() == []
    finally:
        dml.stop()
        wal.close()


def test_pause_waits_for_active_job_and_blocks_started_work():
    started = threading.Event()
    release = threading.Event()
    second_started = threading.Event()
    calls = []

    def execute(job):
        calls.append(job.spec.table)
        if job.spec.table == "t1":
            started.set()
            assert release.wait(5)
        else:
            second_started.set()
        return 1

    dml = DmlQueue(execute, max_parallel_workers=2)
    dml.start()
    try:
        dml.submit(_table_spec("t1"), "alice")
        assert started.wait(2)

        paused = threading.Event()

        def pause():
            dml.pause(timeout=5)
            paused.set()

        thread = threading.Thread(target=pause)
        thread.start()
        time.sleep(0.1)
        assert thread.is_alive(), "pause must wait for the active job"
        release.set()
        thread.join(timeout=5)
        assert paused.is_set()

        dml.submit(_table_spec("t2"), "alice")
        time.sleep(0.1)
        assert not second_started.is_set(), "new work must wait while paused"
        dml.resume()
        assert second_started.wait(2)
    finally:
        release.set()
        dml.stop()

    assert calls == ["t1", "t2"]


def test_pause_timeout_restores_running_state():
    started = threading.Event()
    release = threading.Event()

    def execute(job):
        started.set()
        assert release.wait(5)
        return 1

    dml = DmlQueue(execute, maxsize=2)
    dml.start()
    try:
        dml.submit(_spec(), "alice")
        assert started.wait(2)
        with pytest.raises(RewriteError, match="still running"):
            dml.pause(timeout=0.01)
    finally:
        release.set()
        dml.stop()


def test_queue_cancels_queued_job():
    started = threading.Event()
    release = threading.Event()
    calls = []

    def execute(job):
        calls.append(job.spec.table)
        started.set()
        assert release.wait(5)
        return 1

    dml = DmlQueue(execute, max_parallel_workers=1)
    dml.start()
    try:
        first = dml.submit(_table_spec("t1"), "alice")
        assert started.wait(2)
        second = dml.submit(_table_spec("t2"), "alice")
        result = dml.cancel(second.operation_id)
        assert result["cancelled"] is True
        assert result["status"] == "cancelled"
        assert second.wait(1)
        assert second.status == "cancelled"
        assert second.error_code == "57014"
        assert calls == ["t1"]
        release.set()
        assert first.wait(5)
        assert first.status == "succeeded"
    finally:
        release.set()
        dml.stop()


def test_queue_cancels_running_job_through_callback():
    started = threading.Event()
    release = threading.Event()
    signalled = []

    def execute(job):
        started.set()
        assert release.wait(5)
        raise RuntimeError("interrupted")

    def cancel_running(operation_id):
        signalled.append(operation_id)
        return True

    dml = DmlQueue(
        execute,
        cancel_running=cancel_running,
        maxsize=2,
    )
    dml.start()
    try:
        job = dml.submit(_spec(), "alice")
        assert started.wait(2)
        result = dml.cancel(job.operation_id)
        assert result["cancelled"] is True
        assert signalled == [job.operation_id]
        release.set()
        assert job.wait(5)
        assert job.status == "cancelled"
        assert job.error_code == "57014"
        assert job.error == "canceled by user"
    finally:
        release.set()
        dml.stop()


def test_queue_cancel_unknown_or_finished_is_noop():
    dml = DmlQueue(lambda job: 1, maxsize=2)
    dml.start()
    try:
        missing = dml.cancel("dml_missing")
        assert missing["cancelled"] is False
        assert missing["status"] is None
        job = dml.submit(_spec(), "alice")
        assert job.wait(5)
        finished = dml.cancel(job.operation_id)
        assert finished["cancelled"] is False
        assert finished["status"] == "succeeded"
    finally:
        dml.stop()


def test_queue_cancel_queued_job_records_wal_done(tmp_path):
    started = threading.Event()
    release = threading.Event()
    wal = DmlWal(tmp_path / "dml.wal")

    def execute(job):
        started.set()
        assert release.wait(5)
        return 1

    dml = DmlQueue(execute, wal=wal, max_parallel_workers=1)
    dml.start()
    try:
        first = dml.submit(_table_spec("t1"), "alice")
        assert started.wait(2)
        second = dml.submit(_table_spec("t2"), "alice")
        assert dml.cancel(second.operation_id)["cancelled"] is True
        assert [
            record["operation_id"] for record in wal.pending()
        ] == [first.operation_id]
        release.set()
        assert first.wait(5)
    finally:
        release.set()
        dml.stop()
        wal.close()
