# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Portable DuckDB limits for background worker processes."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

from mdtpdb.sql.text import quote_string_literal


def configure_duckdb_compatibility(connection) -> None:
    """Apply DuckDB 2.0 compatibility defaults used by MDTPDB.

    Untyped NULL stays INTEGER and the pre-2.0 lambda arrow remains accepted
    during the 2.0 migration. Unknown settings are ignored for older DuckDB.
    """
    for statement in (
        "SET legacy_disable_null_type=true",
        "SET lambda_syntax='enable_single_arrow'",
    ):
        try:
            connection.execute(statement)
        except Exception:
            pass


def configure_duckdb_connection(
    connection,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
    temp_directory: str | None = None,
) -> None:
    """Apply configured limits to a worker-local DuckDB connection.

    This is a DuckDB buffer-manager/thread limit, not an OS process cap. It
    keeps background workers from taking the whole host through their own
    query engine while cgroup/Job Object enforcement remains a later layer.
    """
    configure_duckdb_compatibility(connection)
    if temp_directory:
        connection.execute(
            f"SET temp_directory={quote_string_literal(str(temp_directory))}"
        )
    if memory_limit_mb and memory_limit_mb > 0:
        connection.execute(
            f"SET memory_limit='{int(memory_limit_mb)}MB'"
        )
    if threads and threads > 0:
        connection.execute(f"SET threads={int(threads)}")


def make_worker_temp_directory(temp_root: str | None, prefix: str) -> Path | None:
    """Create a per-process spill directory below `<temp_root>/workers`."""
    if not temp_root:
        return None
    root = Path(temp_root) / "workers"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{prefix}-{os.getpid()}-{uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def remove_worker_temp_directory(path: Path | None) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)
