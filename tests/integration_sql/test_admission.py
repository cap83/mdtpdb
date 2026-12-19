"""Global admission queue for interactive queries."""

from __future__ import annotations

import os
import socket
import threading
import time

import pyarrow as pa
import pytest

psycopg = pytest.importorskip("psycopg")

if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
    pytest.skip(
        "self-started server tests are disabled for external-only CI",
        allow_module_level=True,
    )

from mdtpdb.runtime.config import ServerConfig
from mdtpdb.protocols.flight.flight_client import MdtpFlightClient
from mdtpdb.server.server import MdtpServer

from live_server import ADMIN_PASSWORD, INITIAL_PASSWORD, LiveServer

pytestmark = pytest.mark.integration


def _wait_port(port, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"port {port} did not open")


@pytest.fixture
def admission_server(monkeypatch):
    harness = LiveServer(max_sessions=2, max_active_operations=1)
    monkeypatch.setenv("MDTPDB_USER", "admin")
    monkeypatch.setenv("MDTPDB_PASSWORD", INITIAL_PASSWORD)
    config = ServerConfig.load(str(harness.config))
    server = MdtpServer(config)
    thread = threading.Thread(
        target=server.run,
        name="mdtpdb-test-run",
        daemon=True,
    )
    thread.start()
    try:
        _wait_port(harness.pg_port)
        _wait_port(harness.flight_port)
        yield harness, server
    finally:
        server.stop()
        thread.join(timeout=20)
        assert not thread.is_alive(), "coordinator run thread did not stop"
        harness.close()


def test_query_admission_queues_a_new_query(admission_server):
    harness, server = admission_server
    client = MdtpFlightClient(harness.flight_uri)
    try:
        client.login(
            user="admin",
            password=INITIAL_PASSWORD,
            database="main",
        )
        server.admission.acquire()
        result = {}
        errors = []

        def run_query():
            try:
                reader = client.query_reader(
                    "SELECT * FROM range(1000)"
                )
                result["rows"] = reader.read_all().num_rows
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run_query, daemon=True)
        thread.start()
        time.sleep(0.5)
        assert thread.is_alive(), "query bypassed the admission queue"

        server.admission.release()
        thread.join(timeout=20)
        assert not thread.is_alive()
        assert not errors
        assert result["rows"] == 1000
    finally:
        client.close()


def test_ingestion_waits_for_admission(admission_server):
    harness, server = admission_server
    client = MdtpFlightClient(harness.flight_uri)
    try:
        client.login(
            user="admin",
            password=INITIAL_PASSWORD,
            database="main",
        )
        server.admission.acquire()
        result = {}
        errors = []

        def run_ingest():
            try:
                result["ingest"] = client.put(
                    pa.table({"id": [1]}),
                    "admission_ingest",
                    database="main",
                    schema="public",
                    mode="append",
                )
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run_ingest, daemon=True)
        thread.start()
        time.sleep(0.5)
        assert thread.is_alive(), "ingest bypassed the admission queue"

        server.admission.release()
        thread.join(timeout=20)
        assert not thread.is_alive()
        assert not errors
        assert result["ingest"]["rows"] == 1
    finally:
        client.close()


def test_dml_execution_waits_for_admission(admission_server):
    harness, server = admission_server
    admin = harness.connect_admin()
    try:
        admin.execute("CREATE TABLE public.admission_dml (id BIGINT)")
    finally:
        admin.close()
    server.admission.acquire()
    result = {}
    errors = []

    def run_dml():
        try:
            with harness.connect(
                password=ADMIN_PASSWORD,
                database="main",
            ) as conn:
                result["row"] = conn.execute(
                    "INSERT INTO public.admission_dml VALUES (1) WAIT 10"
                ).fetchone()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run_dml, daemon=True)
    thread.start()
    time.sleep(0.5)
    assert thread.is_alive(), "DML bypassed the admission queue"

    server.admission.release()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert not errors
    assert result["row"][0] == "succeeded"
    with harness.connect(password=ADMIN_PASSWORD, database="main") as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.admission_dml"
        ).fetchone()[0] == 1
