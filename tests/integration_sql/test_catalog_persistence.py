"""Self-contained live-server persistence/refresh regression.

Unlike the rest of this directory, these tests start their own short-lived
server so they can restart it and verify that dirty catalog writes survive.
They still use the integration marker and are skipped unless
``MDTPDB_TEST_RUN=1``.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
INITIAL_PASSWORD = "secret123"
ADMIN_PASSWORD = "secret124"
USER_PASSWORD = "Persist2!"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LiveServer:
    def __init__(self, *, max_sessions: int = 4) -> None:
        self.root = ROOT / ".pytest_work" / f"live-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True)
        self.pg_port = _free_port()
        self.flight_port = _free_port()
        self.max_sessions = max_sessions
        self.config = self.root / "server.yaml"
        self.log = self.root / "server.log"
        self.process: subprocess.Popen | None = None
        self._write_config()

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
sessions:
  max_sessions: {self.max_sessions}
  memory_per_session_mb: 256
  threads_per_session: 1
  idle_timeout_seconds: 0
metrics:
  enabled: false
  host: 127.0.0.1
  port: {_free_port()}
  token: ""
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
            [sys.executable, "-m", "mdtpdb.server", "--config", str(self.config)],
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
        raise RuntimeError("server did not open PG port\n" + self.log.read_text(encoding="utf-8"))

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

    def connect(self, *, user: str = "admin", password: str | None = None):
        return psycopg.connect(
            f"postgresql://{user}:{password or ADMIN_PASSWORD}"
            f"@127.0.0.1:{self.pg_port}/main?sslmode=disable",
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


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    try:
        server = LiveServer(max_sessions=12)
    except TypeError:
        # Support test images built before LiveServer gained max_sessions.
        server = LiveServer()
        server.max_sessions = 12
        shutil.rmtree(server.root / "data", ignore_errors=True)
        server._write_config()
    try:
        server.start()
        yield server
    finally:
        server.close()


def test_dirty_catalog_survives_restart(live_server):
    admin = live_server.connect_admin()
    try:
        admin.execute(
            "CREATE TABLE public.persist AS "
            "SELECT * FROM (VALUES (1), (2)) AS t(id)"
        )
        admin.execute(
            f"CREATE USER persist_u WITH PASSWORD '{USER_PASSWORD}'"
        )
        with live_server.connect(
            user="persist_u", password=USER_PASSWORD
        ) as user:
            user.execute(
                f"ALTER USER current_user WITH PASSWORD '{USER_PASSWORD}'"
            )
        admin.execute("GRANT SELECT ON TABLE public.persist TO persist_u")
    finally:
        admin.close()

    live_server.restart()

    admin = live_server.connect_admin()
    try:
        assert admin.execute("SELECT count(*) FROM public.persist").fetchone()[0] == 2
    finally:
        admin.close()

    with live_server.connect(
        user="persist_u", password=USER_PASSWORD
    ) as user:
        assert user.execute("SELECT count(*) FROM public.persist").fetchone()[0] == 2

    admin = live_server.connect_admin()
    try:
        admin.execute("DROP TABLE public.persist")
    finally:
        admin.close()

    live_server.restart()

    admin = live_server.connect_admin()
    try:
        with pytest.raises(psycopg.Error) as exc:
            admin.execute("SELECT * FROM public.persist")
        assert exc.value.sqlstate == "42P01"
    finally:
        admin.close()


def test_refresh_metadata_is_superuser_only(live_server):
    name = f"refresh_{uuid.uuid4().hex[:8]}"
    admin = live_server.connect_admin()
    try:
        admin.execute(f"CREATE USER {name} WITH PASSWORD '{USER_PASSWORD}'")
        with live_server.connect(user=name, password=USER_PASSWORD) as user:
            user.execute(
                f"ALTER USER current_user WITH PASSWORD '{USER_PASSWORD}'"
            )
    finally:
        admin.close()

    with live_server.connect(user=name, password=USER_PASSWORD) as user:
        with pytest.raises(psycopg.Error) as exc:
            user.execute("SELECT mdp_refresh_metadata()")
        assert exc.value.sqlstate == "42501"


def test_concurrent_ddl_and_user_creation(live_server):
    admin = live_server.connect_admin()
    admin.close()

    def create_table(index):
        with live_server.connect(password=ADMIN_PASSWORD) as conn:
            conn.execute(
                f"CREATE TABLE public.concurrent_{index} AS "
                f"SELECT {index} AS id"
            )

    def create_user():
        name = f"concurrent_{uuid.uuid4().hex[:8]}"
        with live_server.connect(password=ADMIN_PASSWORD) as conn:
            conn.execute(f"CREATE USER {name} WITH PASSWORD '{USER_PASSWORD}'")
        return name

    with ThreadPoolExecutor(max_workers=8) as pool:
        tables = [pool.submit(create_table, i) for i in range(6)]
        user = pool.submit(create_user)
        for future in tables:
            future.result()
        user_name = user.result()

    with live_server.connect(password=ADMIN_PASSWORD) as conn:
        for index in range(6):
            assert conn.execute(
                f"SELECT count(*) FROM public.concurrent_{index}"
            ).fetchone()[0] == 1
        cursor = conn.execute(
            "SELECT session_id, user_name, locked_by, blocked_by, lock_state "
            "FROM mdp.sessions"
        )
        assert [item.name for item in cursor.description] == [
            "session_id",
            "user_name",
            "locked_by",
            "blocked_by",
            "lock_state",
        ]

    with live_server.connect(user=user_name, password=USER_PASSWORD) as conn:
        conn.execute(
            f"ALTER USER current_user WITH PASSWORD '{USER_PASSWORD}'"
        )
        assert conn.execute("SELECT 1").fetchone()[0] == 1
