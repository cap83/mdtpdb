# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Portable DuckDB limits for background worker processes."""

from __future__ import annotations


def configure_duckdb_connection(
    connection,
    *,
    memory_limit_mb: int = 0,
    threads: int = 0,
) -> None:
    """Apply configured limits to a worker-local DuckDB connection.

    This is a DuckDB buffer-manager/thread limit, not an OS process cap. It
    keeps background workers from taking the whole host through their own
    query engine while cgroup/Job Object enforcement remains a later layer.
    """
    if memory_limit_mb and memory_limit_mb > 0:
        connection.execute(
            f"SET memory_limit='{int(memory_limit_mb)}MB'"
        )
    if threads and threads > 0:
        connection.execute(f"SET threads={int(threads)}")
