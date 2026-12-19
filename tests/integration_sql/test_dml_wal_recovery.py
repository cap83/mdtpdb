"""DML WAL recovery through the write scheduler process."""

from __future__ import annotations

import time
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
    pytest.skip(
        "self-started server tests are disabled for external-only CI",
        allow_module_level=True,
    )

from mdtpdb.dml.scheduler.queue import DmlJob, DmlSpec, DmlWal

from live_server import LiveServer

pytestmark = pytest.mark.integration


def test_dml_wal_recovers_after_restart():
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        admin = server.connect_admin()
        database = "recover_" + uuid.uuid4().hex[:8]
        admin.execute(f"CREATE DATABASE {database}")
        with server.connect(database=database) as conn:
            conn.execute(
                "CREATE TABLE public.recovered (id BIGINT)"
            )
        admin.close()
        server.stop()

        operation_id = "dml_recover_" + uuid.uuid4().hex[:8]
        sql = "INSERT INTO public.recovered VALUES (7)"
        wal = DmlWal(server.root / "dml.wal")
        try:
            wal.append_enqueue(
                DmlJob(
                    operation_id=operation_id,
                    spec=DmlSpec(
                        kind="insert",
                        sql=sql,
                        database=database,
                        schema="public",
                        table="recovered",
                        parts=[database, "public", "recovered"],
                    ),
                    user="admin",
                )
            )
        finally:
            wal.close()

        server.restart()
        deadline = time.monotonic() + 15
        count = 0
        while time.monotonic() < deadline:
            with server.connect(database=database) as conn:
                count = conn.execute(
                    "SELECT count(*) FROM public.recovered"
                ).fetchone()[0]
                if count:
                    break
            time.sleep(0.1)
        assert count == 1
        with server.connect(database=database) as conn:
            row = conn.execute(
                "SELECT status, rows_affected FROM mdp.dml_queue "
                f"WHERE operation_id = '{operation_id}'"
            ).fetchone()
        assert row == ("succeeded", 1)
    finally:
        server.close()


def _wait_for_result(server, database, operation_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        with server.connect(database=database) as conn:
            count = conn.execute(
                "SELECT count(*) FROM public.recovered"
            ).fetchone()[0]
            row = conn.execute(
                "SELECT status, rows_affected FROM mdp.dml_queue "
                f"WHERE operation_id = '{operation_id}'"
            ).fetchone()
            if count and row and row[0] == "succeeded":
                return count, row
        time.sleep(0.1)
    raise AssertionError(f"DML job {operation_id} did not finish")


def test_duplicate_dml_delivery_after_commit_does_not_duplicate_rows():
    server = LiveServer(max_sessions=2)
    try:
        server.start()
        admin = server.connect_admin()
        database = "duplicate_" + uuid.uuid4().hex[:8]
        admin.execute(f"CREATE DATABASE {database}")
        with server.connect(database=database) as conn:
            conn.execute(
                "CREATE TABLE public.recovered (id BIGINT)"
            )
        admin.close()
        server.stop()

        operation_id = "dml_duplicate_" + uuid.uuid4().hex[:8]
        sql = "INSERT INTO public.recovered VALUES (7)"
        spec = DmlSpec(
            kind="insert",
            sql=sql,
            database=database,
            schema="public",
            table="recovered",
            parts=[database, "public", "recovered"],
        )

        def append_wal():
            wal = DmlWal(server.root / "dml.wal")
            try:
                wal.append_enqueue(
                    DmlJob(
                        operation_id=operation_id,
                        spec=spec,
                        user="admin",
                    )
                )
            finally:
                wal.close()

        append_wal()
        server.restart()
        count, row = _wait_for_result(server, database, operation_id)
        assert count == 1
        assert row[0] == "succeeded"

        server.stop()
        append_wal()
        server.restart()
        count, row = _wait_for_result(server, database, operation_id)
        assert count == 1
        assert row[0] == "succeeded"
    finally:
        server.close()
