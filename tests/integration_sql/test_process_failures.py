"""Failure injection for coordinator-owned process boundaries."""

from __future__ import annotations

import gc
import os
import socket
import threading
import time
import uuid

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

from live_server import INITIAL_PASSWORD, LiveServer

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
def in_process_server(monkeypatch):
    harness = LiveServer(max_sessions=4)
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


def test_metadata_publication_failure_is_visible_to_ddl(in_process_server):
    harness, server = in_process_server
    admin = harness.connect_admin()
    try:
        server.metadata_service.close()
        with pytest.raises(psycopg.Error):
            admin.execute(
                "CREATE TABLE public.publication_failure (id BIGINT)"
            )
    finally:
        admin.close()


def test_metadata_service_restarts_after_crash(in_process_server):
    harness, server = in_process_server
    client = MdtpFlightClient(harness.flight_uri)
    try:
        client.login(
            user="admin",
            password=INITIAL_PASSWORD,
            database="main",
        )
        assert client.query("SELECT 1 AS value").to_pydict() == {
            "value": [1]
        }
    finally:
        client.close()

    old = server.metadata_service._process
    old.terminate()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        current = server.metadata_service._process
        if current is not None and current is not old and current.is_alive():
            break
        time.sleep(0.1)
    else:
        raise AssertionError("metadata service did not restart")

    client = MdtpFlightClient(harness.flight_uri)
    try:
        client.login(
            user="admin",
            password=INITIAL_PASSWORD,
            database="main",
        )
        result = client.query("SELECT 2 AS value")
        assert result.to_pydict() == {"value": [2]}
        del result
        gc.collect()
    finally:
        client.close()

    admin = harness.connect_admin()
    try:
        admin.execute(
            "CREATE TABLE public.metadata_restart (id BIGINT)"
        )
    finally:
        admin.close()


def test_long_flight_stream_survives_catalog_restart(in_process_server):
    harness, server = in_process_server
    admin = harness.connect(password=INITIAL_PASSWORD)
    try:
        database = "stream_" + uuid.uuid4().hex[:8]
        admin.execute(f"CREATE DATABASE {database}")
    finally:
        admin.close()
    with harness.connect(
        password=INITIAL_PASSWORD,
        database=database,
    ) as conn:
        conn.execute(
            "CREATE TABLE public.stream_items AS "
            "SELECT i::BIGINT AS id FROM range(500000) AS t(i)"
        )

    client = MdtpFlightClient(harness.flight_uri)
    try:
        client.login(
            user="admin",
            password=INITIAL_PASSWORD,
            database=database,
        )
        stream = client.query_reader(
            "SELECT id FROM public.stream_items ORDER BY id"
        )
        first = stream.read_chunk()
        assert first.data.num_rows > 0
        assert first.data.num_rows < 500000

        old = server.catalog_service_process._process
        old.terminate()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            current = server.catalog_service_process._process
            if current is not None and current is not old and current.is_alive():
                break
            time.sleep(0.1)
        else:
            raise AssertionError("catalog service did not restart")

        rest = stream.read_all()
        assert first.data.num_rows + rest.num_rows == 500000
        assert stream.read_all().num_rows == 0
    finally:
        client.close()


def test_catalog_service_restarts_after_crash(in_process_server):
    harness, server = in_process_server
    old_queue = server.dml_queue
    old = server.catalog_service_process._process
    old.terminate()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        current = server.catalog_service_process._process
        if current is not None and current is not old and current.is_alive():
            break
        time.sleep(0.1)
    else:
        raise AssertionError("catalog service did not restart")

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if server.dml_queue is not old_queue:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("DML scheduler was not reattached")

    admin = harness.connect_admin()
    try:
        admin.execute("CREATE TABLE public.catalog_restart (id BIGINT)")
        result = admin.execute(
            "INSERT INTO public.catalog_restart VALUES (1) WAIT 10"
        ).fetchone()
        assert result[0] == "succeeded"
        assert admin.execute(
            "SELECT count(*) FROM public.catalog_restart"
        ).fetchone()[0] == 1
    finally:
        admin.close()


def test_flight_gateway_restarts_after_crash(in_process_server):
    harness, server = in_process_server
    client = MdtpFlightClient(harness.flight_uri)
    try:
        client.login(
            user="admin",
            password=INITIAL_PASSWORD,
            database="main",
        )
        result = client.query("SELECT 1 AS value")
        assert result.to_pydict() == {"value": [1]}
        del result
        gc.collect()
    finally:
        client.close()

    old = server.flight_gateway._process
    old.terminate()
    deadline = time.monotonic() + 30
    replaced = None
    while time.monotonic() < deadline:
        current = server.flight_gateway._process
        if current is not None and current is not old and current.is_alive():
            replaced = current
            break
        time.sleep(0.1)
    assert replaced is not None, "Flight gateway did not restart"

    new_client = MdtpFlightClient(harness.flight_uri)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                new_client.login(
                    user="admin",
                    password=INITIAL_PASSWORD,
                    database="main",
                )
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        result = new_client.query("SELECT 2 AS value")
        assert result.to_pydict() == {"value": [2]}
        del result
        gc.collect()
    finally:
        new_client.close()
