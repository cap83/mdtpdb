# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""dbt-postgres integration test against a self-started MDTPDB server."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from live_server import ADMIN_PASSWORD, LiveServer

pytestmark = pytest.mark.integration

_ROOT = Path(__file__).resolve().parents[2]
_EXAMPLE = _ROOT / "examples" / "dbt"


@pytest.fixture
def live_server():
    if os.environ.get("MDTPDB_TEST_EXTERNAL_ONLY") == "1":
        pytest.skip("self-started live server disabled for external-only CI")
    server = LiveServer()
    try:
        server.start()
        yield server
    finally:
        server.close()


@pytest.fixture
def dbt_exe():
    executable = os.environ.get("MDTPDB_DBT_EXE") or shutil.which("dbt")
    if not executable:
        pytest.skip("dbt CLI is not installed")
    return executable


def _run_dbt(
    executable: str,
    project: Path,
    env: dict[str, str],
    command: str,
    *extra_args: str,
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        [
            executable,
            command,
            *extra_args,
            "--profiles-dir",
            ".",
            "--project-dir",
            ".",
        ],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        timeout=180,
    )
    assert completed.returncode == 0, (
        completed.stdout + "\n" + completed.stderr
    )
    return completed


def test_dbt_example_project_view_table_tests_and_incremental(
    live_server,
    dbt_exe,
    tmp_path,
):
    admin = live_server.connect_admin()
    database = "dbt_" + uuid.uuid4().hex[:10]
    try:
        admin.execute(f"CREATE DATABASE {database}")
    finally:
        admin.close()

    with live_server.connect(database=database) as conn:
        conn.execute(
            "CREATE TABLE public.raw_orders "
            "(id INTEGER, status VARCHAR, amount DOUBLE, sold_at TIMESTAMP)"
        )
        conn.execute(
            "INSERT INTO public.raw_orders VALUES "
            "(1, 'paid', 10.0, TIMESTAMP '2026-01-01 10:00:00'), "
            "(2, 'new', 20.0, TIMESTAMP '2026-02-02 10:00:00') WAIT 30"
        )

    project = tmp_path / "dbt_example"
    shutil.copytree(
        _EXAMPLE,
        project,
        ignore=shutil.ignore_patterns(
            "target",
            "logs",
            "dbt_packages",
        ),
    )

    env = os.environ.copy()
    env.update(
        {
            "MDTPDB_DBT_HOST": "127.0.0.1",
            "MDTPDB_DBT_PORT": str(live_server.pg_port),
            "MDTPDB_DBT_DBNAME": database,
            "MDTPDB_DBT_SCHEMA": "dbt_test",
            "MDTPDB_DBT_PASSWORD": ADMIN_PASSWORD,
            "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        }
    )

    microbatch_args = (
        "--event-time-start",
        "2026-01-01",
        "--event-time-end",
        "2026-03-01",
    )
    _run_dbt(dbt_exe, project, env, "seed")
    _run_dbt(dbt_exe, project, env, "run", *microbatch_args)
    _run_dbt(dbt_exe, project, env, "snapshot")
    _run_dbt(dbt_exe, project, env, "test")

    with live_server.connect(database=database) as conn:
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_incremental"
        ).fetchone() == (2,)
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_append"
        ).fetchone() == (2,)
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_merge"
        ).fetchone() == (2,)
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_microbatch"
        ).fetchone() == (2,)
        assert conn.execute(
            "SELECT status, priority FROM dbt_test.orders_statuses "
            "ORDER BY id"
        ).fetchall() == [("paid", "high"), ("new", "low")]
        assert conn.execute(
            "SELECT status, order_count FROM dbt_test.orders_summary "
            "ORDER BY status"
        ).fetchall() == [("new", 1), ("paid", 1)]
        assert conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'dbt_test' "
            "AND table_name IN ('orders_incremental__dbt_tmp', "
            "'orders_snapshot__dbt_tmp')"
        ).fetchall() == []
        assert conn.execute(
            "SELECT id, status, dbt_valid_to FROM dbt_test.orders_snapshot "
            "ORDER BY id"
        ).fetchall() == [(1, "paid", None), (2, "new", None)]

    with live_server.connect(database=database) as conn:
        conn.execute(
            "UPDATE public.raw_orders SET status = 'refunded', amount = 15.0, "
            "sold_at = TIMESTAMP '2026-01-03 10:00:00' WHERE id = 1 WAIT 30"
        )

    # A second incremental run must replace rows in place, not duplicate them,
    # and must leave no permanent staging table behind. The seed must also be
    # repeatable without duplicating its rows, and the snapshot must close the
    # old version and insert the updated one.
    _run_dbt(dbt_exe, project, env, "seed")
    _run_dbt(dbt_exe, project, env, "run", *microbatch_args)
    _run_dbt(dbt_exe, project, env, "snapshot")
    _run_dbt(dbt_exe, project, env, "test")

    with live_server.connect(database=database) as conn:
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_incremental"
        ).fetchone() == (2,)
        assert conn.execute(
            "SELECT id FROM dbt_test.orders_incremental ORDER BY id"
        ).fetchall() == [(1,), (2,)]
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_append"
        ).fetchone() == (4,)
        assert conn.execute(
            "SELECT id, status FROM dbt_test.orders_merge ORDER BY id"
        ).fetchall() == [(1, "refunded"), (2, "new")]
        assert conn.execute(
            "SELECT id, status FROM dbt_test.orders_microbatch ORDER BY id"
        ).fetchall() == [(1, "refunded"), (2, "new")]
        assert conn.execute(
            "SELECT count(*) FROM dbt_test.orders_statuses"
        ).fetchone() == (2,)
        snapshot = conn.execute(
            "SELECT id, status, dbt_valid_to FROM dbt_test.orders_snapshot "
            "ORDER BY id, dbt_valid_from"
        ).fetchall()
        assert len(snapshot) == 3
        assert [
            (row[0], row[1], row[2] is None) for row in snapshot
        ] == [
            (1, "paid", False),
            (1, "refunded", True),
            (2, "new", True),
        ]
        assert conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'dbt_test' "
            "AND table_name = 'orders_snapshot__dbt_tmp'"
        ).fetchall() == []
        assert conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'dbt_test' "
            "AND table_name LIKE 'orders_microbatch__dbt_tmp%'"
        ).fetchall() == []
