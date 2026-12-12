"""Durable DML ingress WAL and bounded queue behaviour."""

from __future__ import annotations

import threading
import time

from mdtpdb.core.dml_queue import DmlQueue, DmlSpec, DmlWal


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
