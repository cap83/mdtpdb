import threading

import pyarrow.parquet as pq
import pytest

from mdtpdb.catalog.metadata.model import UserMetadata
from mdtpdb.catalog.metadata.codec import encode_metadata
from mdtpdb.dml.workers.insert_worker import (
    InsertWorkerError,
    InsertWorkerProcess,
)


def test_insert_worker_runs_duckdb_and_writes_prepared_file(
    metadata_snapshot,
    workdir,
):
    metadata = metadata_snapshot
    table = metadata.get_table("main", "public", "orders")
    table.files = ["part-0.parquet"]
    UserMetadata(name="admin", is_superuser=True)
    metadata.resolve_links()

    output = workdir / "insert.parquet"
    worker = InsertWorkerProcess()
    try:
        rows = worker.execute_insert_batch(
            metadata=encode_metadata(metadata),
            jobs=[
                {
                    "operation_id": "insert-1",
                    "sql": "INSERT INTO public.orders (id) VALUES (1), (2)",
                    "user": "admin",
                    "database": "main",
                }
            ],
            file_path=str(output),
        )
    finally:
        worker.close()

    assert rows == [2]
    assert pq.read_table(output).to_pylist() == [{"id": 1}, {"id": 2}]


def test_insert_worker_cancel_interrupts_running_query(
    metadata_snapshot,
    workdir,
):
    metadata = metadata_snapshot
    table = metadata.get_table("main", "public", "orders")
    table.files = ["part-0.parquet"]
    UserMetadata(name="admin", is_superuser=True)
    metadata.resolve_links()

    worker = InsertWorkerProcess()
    errors = []
    started = threading.Event()

    def run():
        started.set()
        try:
            worker.execute_insert_batch(
                metadata=encode_metadata(metadata),
                jobs=[
                    {
                        "operation_id": "cancel-1",
                        "sql": (
                            "INSERT INTO public.orders "
                            "SELECT i FROM range(1000000000) t(i)"
                        ),
                        "user": "admin",
                        "database": "main",
                    }
                ],
                file_path=str(workdir / "cancel.parquet"),
            )
        except InsertWorkerError as exc:
            errors.append(str(exc))

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert started.wait(2)
        worker.cancel()
        thread.join(timeout=15)
        assert not thread.is_alive(), "cancelled INSERT must stop promptly"
        assert errors, "cancelled INSERT must return an error"
        assert worker.is_alive(), "the worker process stays reusable"
        assert not (workdir / "cancel.parquet").exists()
    finally:
        worker.close()


def test_insert_worker_coalesces_multiple_jobs_into_one_file(
    metadata_snapshot,
    workdir,
):
    metadata = metadata_snapshot
    table = metadata.get_table("main", "public", "orders")
    table.files = ["part-0.parquet"]
    UserMetadata(name="admin", is_superuser=True)
    metadata.resolve_links()

    output = workdir / "batch.parquet"
    worker = InsertWorkerProcess()
    try:
        rows = worker.execute_insert_batch(
            metadata=encode_metadata(metadata),
            jobs=[
                {
                    "operation_id": "batch-1",
                    "sql": "INSERT INTO public.orders (id) VALUES (1)",
                    "user": "admin",
                    "database": "main",
                },
                {
                    "operation_id": "batch-2",
                    "sql": "INSERT INTO public.orders (id) VALUES (2), (3)",
                    "user": "admin",
                    "database": "main",
                },
            ],
            file_path=str(output),
        )
    finally:
        worker.close()

    assert rows == [1, 2]
    assert pq.read_table(output).to_pylist() == [
        {"id": 1},
        {"id": 2},
        {"id": 3},
    ]
