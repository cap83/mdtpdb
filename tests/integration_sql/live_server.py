"""Small self-started MDTPDB server used by end-to-end topic tests.

Set ``MDTPDB_TEST_SERVER_EXE`` to run the same suite against a built artifact
(for example ``dist/mdtpdb/mdtpdb.exe``) instead of ``python -m mdtpdb.server``.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]
INITIAL_PASSWORD = "secret123"
ADMIN_PASSWORD = "secret124"
USER_PASSWORD = "Testpass2!"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LiveServer:
    def __init__(
        self,
        *,
        max_sessions: int = 4,
        max_sessions_per_user: int = 0,
        max_active_operations: int = 0,
        parquet_compression: str | None = None,
    ) -> None:
        self.root = ROOT / ".pytest_work" / f"live-topic-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True)
        self.pg_port = _free_port()
        self.flight_port = _free_port()
        self.max_sessions = max_sessions
        self.max_sessions_per_user = max_sessions_per_user
        self.max_active_operations = max_active_operations
        self.parquet_compression = parquet_compression
        self.config = self.root / "server.yaml"
        self.log = self.root / "server.log"
        self.process: subprocess.Popen | None = None
        self._write_config()

    @property
    def flight_uri(self) -> str:
        return f"grpc://127.0.0.1:{self.flight_port}"

    def _write_config(self) -> None:
        data = self.root / "data"
        data.mkdir()
        system_db = self.root / "system.db"
        template = ROOT / "config" / "catalog_template.duckdb"
        self.config.write_text(
            f"""
metadata_db: {system_db}
metadata_template: {template}
default_db_name: main
default_db_path: {data / 'main'}
temp_root: {self.root / 'tmp'}
compaction:
  enabled: false
  interval_seconds: 60
  min_file_size_mb: 32
  min_files: 4
  target_file_size_mb: 128
  grace_seconds: 300
{self._parquet_config()}
sessions:
  max_sessions: {self.max_sessions}
  max_sessions_per_user: {self.max_sessions_per_user}
  max_active_operations: {self.max_active_operations}
  memory_per_session_mb: 256
  threads_per_session: 1
  idle_timeout_seconds: 0
metrics:
  enabled: false
  host: 127.0.0.1
  port: {_free_port()}
  token: ""
query_log:
  enabled: true
  directory: {self.root / 'query_log'}
  retention_days: 30
  max_query_chars: 65536
  max_file_mb: 64
  queue_size: 10000
  flush_interval_seconds: 0.1
profiling:
  enabled: true
  directory: {self.root / 'query_log'}
  retention_days: 30
  max_query_chars: 65536
  max_file_mb: 64
  queue_size: 10000
  flush_interval_seconds: 0.1
  sample_rate: 1.0
  slow_threshold_ms: 0
  plan_mode: slow
s3:
  enabled: false
tls:
  enabled: false
host: 127.0.0.1
pg_port: {self.pg_port}
flight_port: {self.flight_port}
""".strip()
            + "\n",
            encoding="utf-8",
        )

    def _parquet_config(self) -> str:
        if not self.parquet_compression:
            return ""
        return (
            "parquet:\n"
            f"  compression: {self.parquet_compression}\n"
        )

    def _command(self) -> list[str]:
        exe = os.environ.get("MDTPDB_TEST_SERVER_EXE")
        if exe:
            return [exe, "--config", str(self.config)]
        return [
            sys.executable,
            "-m",
            "mdtpdb.server",
            "--config",
            str(self.config),
        ]

    def start(self) -> None:
        env = os.environ.copy()
        env.update(
            {
                "MDTPDB_USER": "admin",
                "MDTPDB_PASSWORD": INITIAL_PASSWORD,
            }
        )
        self.log.write_text("", encoding="utf-8")
        output = self.log.open("a", encoding="utf-8")
        self.process = subprocess.Popen(
            self._command(),
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(self.log.read_text(encoding="utf-8"))
            try:
                with socket.create_connection(
                    ("127.0.0.1", self.pg_port), timeout=0.2
                ):
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError(
            "server did not open PG port\n" + self.log.read_text(encoding="utf-8")
        )

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.process = None
        # The test process may be a small launcher that starts the real
        # server as a child. Wait until the old listening port is gone before
        # a restart; otherwise the next start can mistake the old server's
        # open port for the new server being ready.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(
                    ("127.0.0.1", self.pg_port),
                    timeout=0.2,
                ):
                    pass
            except OSError:
                break
            time.sleep(0.1)

    def restart(self) -> None:
        self.stop()
        self.start()

    def connect(
        self,
        *,
        user: str = "admin",
        password: str | None = None,
        database: str = "main",
    ):
        return psycopg.connect(
            f"postgresql://{user}:{password or ADMIN_PASSWORD}"
            f"@127.0.0.1:{self.pg_port}/{database}?sslmode=disable",
            connect_timeout=10,
            autocommit=True,
        )

    def connect_admin(self):
        try:
            return self.connect(password=ADMIN_PASSWORD)
        except psycopg.OperationalError:
            conn = self.connect(password=INITIAL_PASSWORD)
            conn.execute(
                f"ALTER USER current_user WITH PASSWORD '{ADMIN_PASSWORD}'"
            )
            return conn

    def close(self) -> None:
        self.stop()
        shutil.rmtree(self.root, ignore_errors=True)
