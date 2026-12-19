"""Live-server backpressure regression for a one-slot DML queue."""

from __future__ import annotations

import threading
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

psycopg = pytest.importorskip("psycopg")

if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
    pytest.skip(
        "self-started server tests are disabled for external-only CI",
        allow_module_level=True,
    )

from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


def test_one_slot_dml_queue_serializes_concurrent_inserts(monkeypatch):
    monkeypatch.setenv("MDTPDB_DML_QUEUE_SIZE", "1")
    monkeypatch.setenv("MDTPDB_DML_INSERT_BATCH_JOBS", "1")
    monkeypatch.setenv("MDTPDB_DML_INSERT_BATCH_WAIT_MS", "0")
    server = LiveServer(max_sessions=16)
    try:
        server.start()
        admin = server.connect_admin()
        database = "queue_" + uuid.uuid4().hex[:8]
        admin.execute(f"CREATE DATABASE {database}")
        admin.close()
        with server.connect(database=database) as conn:
            conn.execute("CREATE TABLE public.queue_items (id BIGINT)")
            conn.execute("INSERT INTO public.queue_items VALUES (1)")

        workers = 12
        barrier = threading.Barrier(workers)

        def insert(index: int):
            barrier.wait(timeout=20)
            with server.connect(
                password=ADMIN_PASSWORD,
                database=database,
            ) as conn:
                return conn.execute(
                    f"INSERT INTO public.queue_items VALUES ({index}) "
                    "WAIT 30"
                ).fetchone()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(insert, range(10, 10 + workers)))

        assert all(result[0] == "succeeded" for result in results)
        with server.connect(database=database) as conn:
            assert conn.execute(
                "SELECT count(*) FROM public.queue_items"
            ).fetchone()[0] == 1 + workers
            assert conn.execute(
                "SELECT count(*) FROM mdp.dml_queue"
            ).fetchone()[0] >= workers
    finally:
        server.close()
