# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Curated, non-secret server settings exposed to clients."""

from __future__ import annotations

import pyarrow as pa

SETTINGS_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("value", pa.string()),
        ("category", pa.string()),
        ("mutable", pa.bool_()),
        ("restart_required", pa.bool_()),
        ("source", pa.string()),
    ]
)

SETTING_PATHS = (
    ("server.host", ("host",), "network"),
    ("server.pg_port", ("pg_port",), "network"),
    ("server.flight_port", ("flight_port",), "network"),
    ("server.default_database", ("default_db_name",), "catalog"),
    ("server.default_database_path", ("default_db_path",), "catalog"),
    ("server.metadata_database", ("metadata_db",), "catalog"),
    ("server.temp_root", ("temp_root",), "storage"),
    ("parquet.compression", ("parquet", "compression"), "storage"),
    ("sessions.max_sessions", ("sessions", "max_sessions"), "sessions"),
    (
        "sessions.max_sessions_per_user",
        ("sessions", "max_sessions_per_user"),
        "sessions",
    ),
    (
        "sessions.memory_per_session_mb",
        ("sessions", "memory_per_session_mb"),
        "sessions",
    ),
    (
        "sessions.threads_per_session",
        ("sessions", "threads_per_session"),
        "sessions",
    ),
    (
        "sessions.idle_timeout_seconds",
        ("sessions", "idle_timeout_seconds"),
        "sessions",
    ),
    ("dml.queue_size", ("dml", "queue_size"), "dml"),
    ("dml.insert_batch_jobs", ("dml", "insert_batch_jobs"), "dml"),
    ("dml.insert_batch_wait_ms", ("dml", "insert_batch_wait_ms"), "dml"),
    ("dml.max_parallel_workers", ("dml", "max_parallel_workers"), "dml"),
    ("dml.worker_memory_mb", ("dml", "worker_memory_mb"), "dml"),
    ("dml.worker_threads", ("dml", "worker_threads"), "dml"),
    ("compaction.enabled", ("compaction", "enabled"), "compaction"),
    (
        "compaction.interval_seconds",
        ("compaction", "interval_seconds"),
        "compaction",
    ),
    ("compaction.min_files", ("compaction", "min_files"), "compaction"),
    (
        "compaction.min_file_size_mb",
        ("compaction", "min_file_size_mb"),
        "compaction",
    ),
    ("workers.process_memory_mb", ("workers", "process_memory_mb"), "workers"),
    ("workers.cgroup_memory_mb", ("workers", "cgroup_memory_mb"), "workers"),
    ("ingestion.worker_processes", ("ingestion", "worker_processes"), "ingestion"),
    ("metrics.enabled", ("metrics", "enabled"), "metrics"),
    ("metrics.host", ("metrics", "host"), "metrics"),
    ("metrics.port", ("metrics", "port"), "metrics"),
    ("tls.enabled", ("tls", "enabled"), "tls"),
    ("s3.enabled", ("s3", "enabled"), "storage"),
    ("s3.region", ("s3", "region"), "storage"),
    ("s3.endpoint", ("s3", "endpoint"), "storage"),
)


def _config_value(config, path: tuple[str, ...]):
    value = config
    for part in path:
        value = getattr(value, part)
    return value


def setting_rows(config, prefix: str = "") -> list[dict]:
    rows = []
    for name, path, category in SETTING_PATHS:
        if prefix and not name.startswith(prefix):
            continue
        try:
            value = _config_value(config, path)
        except AttributeError:
            continue
        rows.append(
            {
                "name": name,
                "value": str(value),
                "category": category,
                "mutable": False,
                "restart_required": True,
                "source": "config",
            }
        )
    return rows
