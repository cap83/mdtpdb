# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Environment overrides for the permanent DML queue/WAL runtime."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class DmlRuntimeSettings:
    """Effective DML queue/WAL settings after environment overrides."""

    queue_size: int
    group_fsync: bool
    group_fsync_window_ms: float
    group_fsync_max_records: int
    group_fsync_max_bytes: int
    insert_batch_jobs: int
    insert_batch_wait_ms: float
    max_parallel_workers: int
    worker_memory_mb: int
    worker_threads: int
    worker_timeout_seconds: int
    file_prefilter: bool


def _env_int(
    environ: Mapping[str, str],
    name: str,
    default: int,
    minimum: int,
) -> int:
    raw = environ.get(name, str(default))
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return default


def _env_float(
    environ: Mapping[str, str],
    name: str,
    default: float,
    minimum: float,
) -> float:
    raw = environ.get(name, str(default))
    try:
        return max(minimum, float(raw))
    except (TypeError, ValueError):
        return default


def read_dml_runtime_settings(
    dml,
    environ: Mapping[str, str] | None = None,
) -> DmlRuntimeSettings:
    """Resolve DML runtime settings from config plus MDTPDB_DML_* variables.

    Invalid numeric environment values fall back to the configured value, as
    the historical server startup path did.
    """
    env = os.environ if environ is None else environ

    raw_group_fsync = env.get(
        "MDTPDB_DML_GROUP_FSYNC",
        "1" if dml.group_fsync else "0",
    )
    group_fsync = raw_group_fsync.strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    raw_file_prefilter = env.get(
        "MDTPDB_DML_FILE_PREFILTER",
        "1" if dml.file_prefilter else "0",
    )
    file_prefilter = raw_file_prefilter.strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    return DmlRuntimeSettings(
        queue_size=_env_int(env, "MDTPDB_DML_QUEUE_SIZE", dml.queue_size, 1),
        group_fsync=group_fsync,
        group_fsync_window_ms=_env_float(
            env,
            "MDTPDB_DML_GROUP_FSYNC_WINDOW_MS",
            dml.group_fsync_window_ms,
            0.0,
        ),
        group_fsync_max_records=_env_int(
            env,
            "MDTPDB_DML_GROUP_FSYNC_MAX_RECORDS",
            dml.group_fsync_max_records,
            1,
        ),
        group_fsync_max_bytes=_env_int(
            env,
            "MDTPDB_DML_GROUP_FSYNC_MAX_BYTES",
            dml.group_fsync_max_bytes,
            1,
        ),
        insert_batch_jobs=_env_int(
            env,
            "MDTPDB_DML_INSERT_BATCH_JOBS",
            dml.insert_batch_jobs,
            1,
        ),
        insert_batch_wait_ms=_env_float(
            env,
            "MDTPDB_DML_INSERT_BATCH_WAIT_MS",
            dml.insert_batch_wait_ms,
            0.0,
        ),
        max_parallel_workers=_env_int(
            env,
            "MDTPDB_DML_MAX_PARALLEL_WORKERS",
            dml.max_parallel_workers,
            1,
        ),
        worker_memory_mb=_env_int(
            env,
            "MDTPDB_DML_WORKER_MEMORY_MB",
            dml.worker_memory_mb,
            0,
        ),
        worker_threads=_env_int(
            env,
            "MDTPDB_DML_WORKER_THREADS",
            dml.worker_threads,
            0,
        ),
        worker_timeout_seconds=_env_int(
            env,
            "MDTPDB_DML_WORKER_TIMEOUT_SECONDS",
            dml.worker_timeout_seconds,
            0,
        ),
        file_prefilter=file_prefilter,
    )
