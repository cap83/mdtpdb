"""Self-started primary/replica catalog replication regression."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest

from mdtpdb.replication.client import ReplicationClient, ReplicationClientError

pytestmark = pytest.mark.integration

if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
    pytest.skip(
        "self-started primary/replica tests are disabled for external-only CI",
        allow_module_level=True,
    )

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "ReplTest2026!"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_config(
    path: Path,
    *,
    metadata_db: Path,
    shared_root: Path,
    pg_port: int,
    flight_port: int,
    replication: dict,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""
metadata_db: '{metadata_db}'
metadata_template: '{ROOT / 'config' / 'catalog_template.duckdb'}'
default_db_name: main
default_db_path: '{shared_root / 'data' / 'main'}'
read_only: false
snapshot_registry: '{path.parent / 'snapshot_registry'}'
temp_root: '{path.parent / 'tmp'}'
host: 127.0.0.1
pg_port: {pg_port}
flight_port: {flight_port}
compaction:
  enabled: false
  interval_seconds: 60
  min_file_size_mb: 32
  min_files: 4
  target_file_size_mb: 128
  grace_seconds: 300
sessions:
  max_sessions: 20
  max_sessions_per_user: 10
  memory_per_session_mb: 256
  threads_per_session: 1
  idle_timeout_seconds: 0
metrics:
  enabled: false
  host: 127.0.0.1
  port: {_free_port()}
  token: ""
query_log:
  enabled: false
s3:
  enabled: false
tls:
  enabled: false
replication:
  enabled: true
  cluster_id: repltest
  node_id: {replication['node_id']}
  role: {replication['role']}
  primary_url: '{replication.get('primary_url', '')}'
  token: 'repl-secret'
  poll_interval_ms: 100
  wait_ms: 1000
  batch_size: 64
  verify_files: true
""".strip()
        + "\n",
        encoding="utf-8",
    )


def _wait_port(port: int, process: subprocess.Popen, name: str) -> None:
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"{name} exited with {process.returncode}"
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"{name} did not open port {port}")


def _connect(port: int):
    return psycopg.connect(
        f"postgresql://admin:{PASSWORD}@127.0.0.1:{port}/main?sslmode=disable",
        connect_timeout=5,
        autocommit=True,
    )


def _start(config: Path, *, bootstrap: bool = False) -> subprocess.Popen:
    env = os.environ.copy()
    if bootstrap:
        env.update(
            {
                "MDTPDB_USER": "admin",
                "MDTPDB_PASSWORD": PASSWORD,
                "MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE": "0",
            }
        )
    return subprocess.Popen(
        [sys.executable, "-m", "mdtpdb.server", "--config", str(config)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _status(port: int) -> tuple:
    with _connect(port) as conn:
        return conn.execute(
            "SELECT * FROM mdp_replication_status()"
        ).fetchone()


def _wait_applied(port: int, version: int) -> tuple:
    deadline = time.monotonic() + 20
    last = None
    while time.monotonic() < deadline:
        try:
            last = _status(port)
            if last and int(last[5] or 0) >= version:
                return last
        except Exception as exc:
            last = exc
        time.sleep(0.2)
    raise AssertionError(
        f"replica did not reach version {version}: {last!r}"
    )


def _stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def test_primary_replica_catalog_replication_and_promote(tmp_path):
    shared = tmp_path / "shared"
    primary_dir = tmp_path / "primary"
    replica_dir = tmp_path / "replica"
    (shared / "data").mkdir(parents=True)
    primary_dir.mkdir()
    replica_dir.mkdir()
    primary_pg = _free_port()
    primary_flight = _free_port()
    replica_pg = _free_port()
    replica_flight = _free_port()
    primary_config = primary_dir / "server.yaml"
    replica_config = replica_dir / "server.yaml"

    _write_config(
        primary_config,
        metadata_db=primary_dir / "system.db",
        shared_root=shared,
        pg_port=primary_pg,
        flight_port=primary_flight,
        replication={
            "node_id": "primary",
            "role": "primary",
        },
    )
    _write_config(
        replica_config,
        metadata_db=replica_dir / "system.db",
        shared_root=shared,
        pg_port=replica_pg,
        flight_port=replica_flight,
        replication={
            "node_id": "replica",
            "role": "replica",
            "primary_url": f"grpc://127.0.0.1:{primary_flight}",
            "verify_files": True,
        },
    )

    primary = None
    replica = None
    try:
        primary = _start(primary_config, bootstrap=True)
        _wait_port(primary_pg, primary, "primary")
        _wait_port(primary_flight, primary, "primary Flight")
        bad_client = ReplicationClient(
            f"grpc://127.0.0.1:{primary_flight}",
            "wrong",
        )
        try:
            with pytest.raises(ReplicationClientError):
                bad_client.identity()
        finally:
            bad_client.close()
        with _connect(primary_pg) as conn:
            conn.execute(
                "CREATE TABLE public.repl_events (id INTEGER, note VARCHAR)"
            )
            conn.execute(
                "INSERT INTO public.repl_events VALUES "
                "(1, 'one'), (2, 'two') WAIT 10"
            )
            seed_version = int(
                conn.execute(
                    "SELECT * FROM mdp_replication_status()"
                ).fetchone()[5]
            )
            primary_view = conn.execute(
                "SELECT role, read_only, state, applied_version, "
                "primary_version, lag_versions, last_change_at "
                "FROM mdp.replication_status"
            ).fetchone()
            assert primary_view[0] == "primary"
            assert primary_view[1] is False
            assert primary_view[2] == "primary"
            assert primary_view[3] == seed_version
            assert primary_view[4] == seed_version
            assert primary_view[5] == 0
            assert primary_view[6] is not None
            age = (
                datetime.now(timezone.utc).replace(tzinfo=None)
                - primary_view[6]
            ).total_seconds()
            assert -5 < age < 120
            seed_path = tmp_path / "seed.duckdb"
            conn.execute(
                "SELECT * FROM mdp_backup_metadata("
                f"'{seed_path.as_posix()}')"
            ).fetchall()

        shutil.copy2(seed_path, replica_dir / "system.db")
        replica = _start(replica_config)
        _wait_port(replica_pg, replica, "replica")
        initial = _wait_applied(replica_pg, seed_version)
        assert initial[0] == "replica"
        assert initial[1] is True

        with _connect(replica_pg) as conn:
            replica_view = conn.execute(
                "SELECT role, read_only, cluster_id, node_id, state, "
                "applied_version, primary_version, lag_versions, "
                "last_checked_at, last_error FROM mdp.replication_status"
            ).fetchone()
            assert replica_view[0] == "replica"
            assert replica_view[1] is True
            assert replica_view[2] == "repltest"
            assert replica_view[3] == "replica"
            assert replica_view[4] in {"idle", "starting", "applying", "retrying"}
            assert replica_view[5] >= seed_version
            assert replica_view[6] >= replica_view[5]
            assert replica_view[7] >= 0
            assert replica_view[8] is not None
            assert replica_view[9] is None
            server_info = conn.execute(
                "SELECT mode, read_only FROM mdp.server_info"
            ).fetchone()
            assert server_info == ("replica", True)
            assert conn.execute(
                "SELECT count(*) FROM public.repl_events"
            ).fetchone()[0] == 2
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(
                    "INSERT INTO public.repl_events VALUES (99, 'bad') WAIT 5"
                )
            assert exc.value.sqlstate == "25006"
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(
                    "CREATE USER read_only_user WITH PASSWORD 'secret123'"
                )
            assert exc.value.sqlstate == "25006"
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(
                    "SELECT * FROM mdp_backup_metadata("
                    "'.tmp/read-only-metadata.duckdb')"
                )
            assert exc.value.sqlstate == "25006"
            conn.execute(
                "CREATE TEMP TABLE read_only_tmp AS SELECT 1 AS id"
            )
            conn.execute("INSERT INTO read_only_tmp VALUES (2)")
            assert conn.execute(
                "SELECT count(*) FROM read_only_tmp"
            ).fetchone()[0] == 2

        with _connect(primary_pg) as conn:
            conn.execute(
                "INSERT INTO public.repl_events VALUES (3, 'three') WAIT 10"
            )
            conn.execute("CREATE TABLE public.repl_temporary (id INTEGER)")
            change_version = int(
                conn.execute(
                    "SELECT * FROM mdp_replication_status()"
                ).fetchone()[5]
            )

        _wait_applied(replica_pg, change_version)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with _connect(replica_pg) as conn:
                    count = conn.execute(
                        "SELECT count(*) FROM public.repl_events"
                    ).fetchone()[0]
                    temp = conn.execute(
                        "SELECT count(*) FROM public.repl_temporary"
                    ).fetchone()[0]
                if count == 3 and temp == 0:
                    break
            except psycopg.Error:
                pass
            time.sleep(0.2)
        else:
            raise AssertionError("replica did not apply primary DML/DDL")

        with _connect(primary_pg) as conn:
            conn.execute("DROP TABLE public.repl_temporary")
            drop_version = int(
                conn.execute(
                    "SELECT * FROM mdp_replication_status()"
                ).fetchone()[5]
            )
        _wait_applied(replica_pg, drop_version)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with _connect(replica_pg) as conn:
                    conn.execute("SELECT count(*) FROM public.repl_temporary")
            except psycopg.errors.UndefinedTable:
                break
            time.sleep(0.2)
        else:
            raise AssertionError("replica did not apply primary DROP TABLE")

        _stop(primary)
        primary = None
        with _connect(replica_pg) as conn:
            rows = conn.execute(
                "SELECT * FROM mdp_promote_replica(true)"
            ).fetchall()
            assert rows[0][0] is True
            assert rows[0][1] == "primary"
            assert rows[0][3] is False
            conn.execute(
                "INSERT INTO public.repl_events VALUES (4, 'promoted') WAIT 10"
            )
            assert conn.execute(
                "SELECT count(*) FROM public.repl_events"
            ).fetchone()[0] == 4

        _stop(replica)
        replica = _start(replica_config)
        _wait_port(replica_pg, replica, "replica-restart")
        restarted = _wait_applied(replica_pg, 2)
        assert restarted[0] == "primary"
        assert restarted[1] is False
        assert restarted[4] >= 2
    finally:
        _stop(replica)
        _stop(primary)
