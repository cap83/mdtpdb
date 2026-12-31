# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Server configuration.

Server-level settings (metadata catalog location, listening ports) are read
from a YAML file. Environment variables are reserved for one-shot secret/path
bootstrap and explicit runtime overrides such as the `dml.*` settings; the
same precedence is used by the official Postgres image style: YAML defaults,
then environment overrides.
"""

import os
import socket
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from mdtpdb.runtime.duckdb_extensions import normalize_extension_names
from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.logger import log
from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    normalize_parquet_compression,
)

DEFAULT_CONFIG_PATH = "config/server.yaml"
DEFAULT_METADATA_DB = "data/system.db"
DEFAULT_METADATA_TEMPLATE = "config/catalog_template.duckdb"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PG_PORT = 5432
DEFAULT_FLIGHT_PORT = 8815
DEFAULT_DB_NAME = "main"
DEFAULT_DB_PATH = "data/main"
DEFAULT_SNAPSHOT_REGISTRY = "data/snapshot_registry"

DEFAULT_TEMP_ROOT = "data/tmp"
DEFAULT_COMPACTION_INTERVAL = 60
DEFAULT_COMPACTION_MIN_FILE_SIZE_MB = 32
DEFAULT_COMPACTION_MIN_FILES = 4
DEFAULT_COMPACTION_TARGET_FILE_SIZE_MB = 128
DEFAULT_COMPACTION_GRACE_SECONDS = 300
DEFAULT_COMPACTION_MAX_RUN_SECONDS = 120
DEFAULT_COMPACTION_MAX_BATCH_SECONDS = 30
DEFAULT_COMPACTION_MERGE_MEMORY_MB = 512
DEFAULT_COMPACTION_MERGE_THREADS = 1

DEFAULT_MAX_SESSIONS = 50
DEFAULT_MAX_SESSIONS_PER_USER = 0
DEFAULT_IDLE_TIMEOUT_SECONDS = 900

DEFAULT_DML_QUEUE_SIZE = 10000
DEFAULT_DML_INSERT_BATCH_JOBS = 64
DEFAULT_DML_INSERT_BATCH_WAIT_MS = 250
DEFAULT_DML_MAX_PARALLEL_WORKERS = 4
DEFAULT_DML_WORKER_MEMORY_MB = 512
DEFAULT_DML_WORKER_THREADS = 4
DEFAULT_DML_WORKER_TIMEOUT_SECONDS = 86400
DEFAULT_DML_FILE_PREFILTER = True
DEFAULT_DML_GROUP_FSYNC = False
DEFAULT_DML_GROUP_FSYNC_WINDOW_MS = 5.0
DEFAULT_DML_GROUP_FSYNC_MAX_RECORDS = 256
DEFAULT_DML_GROUP_FSYNC_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_INGESTION_WORKER_PROCESSES = 2
DEFAULT_WORKER_PROCESS_MEMORY_MB = 0
DEFAULT_WORKER_CGROUP_ROOT = ""
DEFAULT_WORKER_CGROUP_MEMORY_MB = 0

DEFAULT_METRICS_ENABLED = True
DEFAULT_METRICS_HOST = "127.0.0.1"
DEFAULT_METRICS_PORT = 9090

DEFAULT_REPLICATION_ENABLED = False
DEFAULT_REPLICATION_ROLE = "primary"
DEFAULT_REPLICATION_CLUSTER_ID = "default"
DEFAULT_REPLICATION_POLL_INTERVAL_MS = 250
DEFAULT_REPLICATION_WAIT_MS = 5000
DEFAULT_REPLICATION_BATCH_SIZE = 256
DEFAULT_REPLICATION_VERIFY_FILES = True

DEFAULT_TLS_ENABLED = False
DEFAULT_TLS_CERT_FILE = ""
DEFAULT_TLS_KEY_FILE = ""
DEFAULT_TLS_CA_FILE = ""

DEFAULT_S3_ENABLED = False
DEFAULT_S3_REGION = ""
DEFAULT_S3_ENDPOINT = ""
DEFAULT_S3_ACCESS_KEY_ID = ""
DEFAULT_S3_SECRET_ACCESS_KEY = ""
DEFAULT_S3_SESSION_TOKEN = ""
DEFAULT_S3_URL_STYLE = "vhost"
DEFAULT_S3_USE_SSL = True
DEFAULT_S3_INSTALL_EXTENSION = True

DEFAULT_DUCKDB_EXTENSIONS_ENABLED = ()
DEFAULT_DUCKDB_EXTENSIONS_INSTALL = False
DEFAULT_DUCKDB_EXTENSIONS_DIRECTORY = ""

DEFAULT_QUERY_LOG_ENABLED = True
DEFAULT_QUERY_LOG_DIRECTORY = "data/query_log"
DEFAULT_QUERY_LOG_RETENTION_DAYS = 30
DEFAULT_QUERY_LOG_MAX_QUERY_CHARS = 65536
DEFAULT_QUERY_LOG_MAX_FILE_MB = 64
DEFAULT_QUERY_LOG_QUEUE_SIZE = 10000
DEFAULT_QUERY_LOG_FLUSH_INTERVAL_SECONDS = 1.0

DEFAULT_PROFILING_ENABLED = True
DEFAULT_PROFILING_RETENTION_DAYS = 7
DEFAULT_PROFILING_MAX_QUERY_CHARS = 65536
DEFAULT_PROFILING_MAX_FILE_MB = 64
DEFAULT_PROFILING_QUEUE_SIZE = 10000
DEFAULT_PROFILING_FLUSH_INTERVAL_SECONDS = 1.0
DEFAULT_PROFILING_SAMPLE_RATE = 1.0
DEFAULT_PROFILING_SLOW_THRESHOLD_MS = 500.0
DEFAULT_PROFILING_PLAN_MODE = "slow"
PROFILING_PLAN_MODES = ("off", "slow", "all")


@dataclass
class SessionsConfig:
    """Limits for user sessions and their resources."""

    max_sessions: int = DEFAULT_MAX_SESSIONS
    max_sessions_per_user: int = DEFAULT_MAX_SESSIONS_PER_USER
    memory_per_session_mb: int = 0
    threads_per_session: int = 0
    idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT_SECONDS
    max_active_operations: int = 0


def _sessions_config(data: dict, config_path) -> SessionsConfig:
    raw = data.get("sessions")

    if raw is None:
        return SessionsConfig()

    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'sessions' must be a mapping"
        )

    def _int(key: str, default: int, minimum: int) -> int:
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError) as e:
            raise StartupError(
                f"Config file '{config_path}': 'sessions.{key}' must be an integer"
            ) from e

        if value < minimum:
            raise StartupError(
                f"Config file '{config_path}': 'sessions.{key}' must be >= {minimum}"
            )

        return value

    return SessionsConfig(
        max_sessions=_int("max_sessions", DEFAULT_MAX_SESSIONS, 1),
        max_sessions_per_user=_int(
            "max_sessions_per_user", DEFAULT_MAX_SESSIONS_PER_USER, 0
        ),
        memory_per_session_mb=_int("memory_per_session_mb", 0, 0),
        threads_per_session=_int("threads_per_session", 0, 0),
        idle_timeout_seconds=_int(
            "idle_timeout_seconds", DEFAULT_IDLE_TIMEOUT_SECONDS, 0
        ),
        max_active_operations=_int("max_active_operations", 0, 0),
    )


@dataclass
class WorkersConfig:
    """OS-level limits for execution worker processes."""

    # Zero disables the OS cap. DuckDB memory limits are configured per
    # worker class (dml.*, compaction.*, sessions.*).
    process_memory_mb: int = DEFAULT_WORKER_PROCESS_MEMORY_MB
    # Linux only: delegated cgroup v2 directory for worker leaf groups.
    cgroup_root: str = DEFAULT_WORKER_CGROUP_ROOT
    # Linux only: aggregate memory cap for all child leaf groups (0 = off).
    cgroup_memory_mb: int = DEFAULT_WORKER_CGROUP_MEMORY_MB


def _workers_config(data: dict, config_path) -> WorkersConfig:
    raw = data.get("workers")
    if raw is None:
        return WorkersConfig()
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'workers' must be a mapping"
        )
    try:
        memory_mb = int(
            raw.get("process_memory_mb", DEFAULT_WORKER_PROCESS_MEMORY_MB)
        )
    except (TypeError, ValueError) as exc:
        raise StartupError(
            f"Config file '{config_path}': "
            "'workers.process_memory_mb' must be an integer"
        ) from exc
    if memory_mb < 0:
        raise StartupError(
            f"Config file '{config_path}': "
            "'workers.process_memory_mb' must be >= 0"
        )
    cgroup_root = raw.get("cgroup_root", DEFAULT_WORKER_CGROUP_ROOT)
    if not isinstance(cgroup_root, str):
        raise StartupError(
            f"Config file '{config_path}': "
            "'workers.cgroup_root' must be a string"
        )
    try:
        cgroup_memory_mb = int(
            raw.get("cgroup_memory_mb", DEFAULT_WORKER_CGROUP_MEMORY_MB)
        )
    except (TypeError, ValueError) as exc:
        raise StartupError(
            f"Config file '{config_path}': "
            "'workers.cgroup_memory_mb' must be an integer"
        ) from exc
    if cgroup_memory_mb < 0:
        raise StartupError(
            f"Config file '{config_path}': "
            "'workers.cgroup_memory_mb' must be >= 0"
        )
    return WorkersConfig(
        process_memory_mb=memory_mb,
        cgroup_root=cgroup_root.strip(),
        cgroup_memory_mb=cgroup_memory_mb,
    )


@dataclass
class DmlConfig:
    """Permanent DML queue and INSERT coalescing settings."""

    queue_size: int = DEFAULT_DML_QUEUE_SIZE
    insert_batch_jobs: int = DEFAULT_DML_INSERT_BATCH_JOBS
    insert_batch_wait_ms: float = DEFAULT_DML_INSERT_BATCH_WAIT_MS
    max_parallel_workers: int = DEFAULT_DML_MAX_PARALLEL_WORKERS
    worker_memory_mb: int = DEFAULT_DML_WORKER_MEMORY_MB
    worker_threads: int = DEFAULT_DML_WORKER_THREADS
    # Per-job worker RPC deadline; 0 disables the deadline.
    worker_timeout_seconds: int = DEFAULT_DML_WORKER_TIMEOUT_SECONDS
    # Optional file-level WHERE prefilter for UPDATE/DELETE.
    file_prefilter: bool = DEFAULT_DML_FILE_PREFILTER
    group_fsync: bool = DEFAULT_DML_GROUP_FSYNC
    group_fsync_window_ms: float = DEFAULT_DML_GROUP_FSYNC_WINDOW_MS
    group_fsync_max_records: int = DEFAULT_DML_GROUP_FSYNC_MAX_RECORDS
    group_fsync_max_bytes: int = DEFAULT_DML_GROUP_FSYNC_MAX_BYTES


def _dml_config(data: dict, config_path) -> DmlConfig:
    raw = data.get("dml")

    if raw is None:
        return DmlConfig()

    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'dml' must be a mapping"
        )

    def _int(key: str, default: int, minimum: int) -> int:
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError) as e:
            raise StartupError(
                f"Config file '{config_path}': 'dml.{key}' must be an integer"
            ) from e

        if value < minimum:
            raise StartupError(
                f"Config file '{config_path}': 'dml.{key}' must be >= {minimum}"
            )

        return value

    try:
        wait_ms = float(
            raw.get("insert_batch_wait_ms", DEFAULT_DML_INSERT_BATCH_WAIT_MS)
        )
    except (TypeError, ValueError) as e:
        raise StartupError(
            f"Config file '{config_path}': 'dml.insert_batch_wait_ms' "
            "must be a number"
        ) from e

    if wait_ms < 0:
        raise StartupError(
            f"Config file '{config_path}': 'dml.insert_batch_wait_ms' "
            "must be >= 0"
        )

    group_fsync = raw.get("group_fsync", DEFAULT_DML_GROUP_FSYNC)
    if not isinstance(group_fsync, bool):
        raise StartupError(
            f"Config file '{config_path}': 'dml.group_fsync' "
            "must be a boolean"
        )

    file_prefilter = raw.get(
        "file_prefilter",
        DEFAULT_DML_FILE_PREFILTER,
    )
    if not isinstance(file_prefilter, bool):
        raise StartupError(
            f"Config file '{config_path}': 'dml.file_prefilter' "
            "must be a boolean"
        )

    try:
        group_fsync_window_ms = float(
            raw.get(
                "group_fsync_window_ms",
                DEFAULT_DML_GROUP_FSYNC_WINDOW_MS,
            )
        )
    except (TypeError, ValueError) as e:
        raise StartupError(
            f"Config file '{config_path}': "
            "'dml.group_fsync_window_ms' must be a number"
        ) from e
    if group_fsync_window_ms < 0:
        raise StartupError(
            f"Config file '{config_path}': "
            "'dml.group_fsync_window_ms' must be >= 0"
        )

    group_fsync_max_records = _int(
        "group_fsync_max_records",
        DEFAULT_DML_GROUP_FSYNC_MAX_RECORDS,
        1,
    )
    group_fsync_max_bytes = _int(
        "group_fsync_max_bytes",
        DEFAULT_DML_GROUP_FSYNC_MAX_BYTES,
        1,
    )

    return DmlConfig(
        queue_size=_int("queue_size", DEFAULT_DML_QUEUE_SIZE, 1),
        insert_batch_jobs=_int(
            "insert_batch_jobs", DEFAULT_DML_INSERT_BATCH_JOBS, 1
        ),
        insert_batch_wait_ms=wait_ms,
        max_parallel_workers=_int(
            "max_parallel_workers", DEFAULT_DML_MAX_PARALLEL_WORKERS, 1
        ),
        worker_memory_mb=_int(
            "worker_memory_mb", DEFAULT_DML_WORKER_MEMORY_MB, 0
        ),
        worker_threads=_int(
            "worker_threads", DEFAULT_DML_WORKER_THREADS, 0
        ),
        worker_timeout_seconds=_int(
            "worker_timeout_seconds",
            DEFAULT_DML_WORKER_TIMEOUT_SECONDS,
            0,
        ),
        file_prefilter=file_prefilter,
        group_fsync=group_fsync,
        group_fsync_window_ms=group_fsync_window_ms,
        group_fsync_max_records=group_fsync_max_records,
        group_fsync_max_bytes=group_fsync_max_bytes,
    )


@dataclass
class CompactionConfig:
    """Background compaction of small parquet files."""

    enabled: bool = True
    interval_seconds: int = DEFAULT_COMPACTION_INTERVAL
    min_file_size_mb: int = DEFAULT_COMPACTION_MIN_FILE_SIZE_MB
    min_files: int = DEFAULT_COMPACTION_MIN_FILES
    target_file_size_mb: int = DEFAULT_COMPACTION_TARGET_FILE_SIZE_MB
    grace_seconds: int = DEFAULT_COMPACTION_GRACE_SECONDS
    # Soft budget for one background/manual run. 0 means unlimited.
    max_run_seconds: int = DEFAULT_COMPACTION_MAX_RUN_SECONDS
    # Hard budget for one COPY/merge; 0 disables interruption.
    max_batch_seconds: int = DEFAULT_COMPACTION_MAX_BATCH_SECONDS
    # DuckDB limits for the separate merge worker (0 disables that limit).
    merge_memory_mb: int = DEFAULT_COMPACTION_MERGE_MEMORY_MB
    merge_threads: int = DEFAULT_COMPACTION_MERGE_THREADS
    # Background compaction yields while permanent DML is queued/running.
    defer_if_dml_pending: bool = True

    @property
    def min_file_size_bytes(self) -> int:
        return self.min_file_size_mb * 1024 * 1024

    @property
    def target_file_size_bytes(self) -> int:
        return self.target_file_size_mb * 1024 * 1024


def _compaction_config(data: dict, config_path) -> CompactionConfig:
    raw = data.get("compaction")

    if raw is None:
        return CompactionConfig()

    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'compaction' must be a mapping"
        )

    def _int(key: str, default: int, minimum: int) -> int:
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError) as e:
            raise StartupError(
                f"Config file '{config_path}': 'compaction.{key}' must be an integer"
            ) from e

        if value < minimum:
            raise StartupError(
                f"Config file '{config_path}': 'compaction.{key}' must be >= {minimum}"
            )

        return value

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise StartupError(
            f"Config file '{config_path}': 'compaction.enabled' must be a boolean"
        )

    defer_if_dml_pending = raw.get("defer_if_dml_pending", True)
    if not isinstance(defer_if_dml_pending, bool):
        raise StartupError(
            f"Config file '{config_path}': "
            "'compaction.defer_if_dml_pending' must be a boolean"
        )

    return CompactionConfig(
        enabled=enabled,
        interval_seconds=_int(
            "interval_seconds", DEFAULT_COMPACTION_INTERVAL, 1
        ),
        min_file_size_mb=_int(
            "min_file_size_mb", DEFAULT_COMPACTION_MIN_FILE_SIZE_MB, 1
        ),
        min_files=_int("min_files", DEFAULT_COMPACTION_MIN_FILES, 2),
        target_file_size_mb=_int(
            "target_file_size_mb", DEFAULT_COMPACTION_TARGET_FILE_SIZE_MB, 1
        ),
        grace_seconds=_int(
            "grace_seconds", DEFAULT_COMPACTION_GRACE_SECONDS, 0
        ),
        max_run_seconds=_int(
            "max_run_seconds", DEFAULT_COMPACTION_MAX_RUN_SECONDS, 0
        ),
        max_batch_seconds=_int(
            "max_batch_seconds", DEFAULT_COMPACTION_MAX_BATCH_SECONDS, 0
        ),
        merge_memory_mb=_int(
            "merge_memory_mb", DEFAULT_COMPACTION_MERGE_MEMORY_MB, 0
        ),
        merge_threads=_int(
            "merge_threads", DEFAULT_COMPACTION_MERGE_THREADS, 0
        ),
        defer_if_dml_pending=defer_if_dml_pending,
    )


@dataclass
class ParquetConfig:
    """Compression policy for managed parquet files."""

    compression: str = DEFAULT_PARQUET_COMPRESSION


def _parquet_config(data: dict, config_path) -> ParquetConfig:
    raw = data.get("parquet")
    if raw is None:
        return ParquetConfig()
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'parquet' must be a mapping"
        )

    value = raw.get("compression", DEFAULT_PARQUET_COMPRESSION)
    env_value = os.environ.get("MDTPDB_PARQUET_COMPRESSION")
    if env_value is not None:
        value = env_value
    try:
        compression = normalize_parquet_compression(value)
    except (TypeError, ValueError) as exc:
        raise StartupError(
            f"Config file '{config_path}': 'parquet.compression' "
            "must be one of snappy, zstd, none"
        ) from exc
    return ParquetConfig(compression=compression)


@dataclass
class IngestionConfig:
    """Streaming Flight ingestion worker pool."""

    worker_processes: int = DEFAULT_INGESTION_WORKER_PROCESSES


def _ingestion_config(data: dict, config_path) -> IngestionConfig:
    raw = data.get("ingestion")
    if raw is None:
        return IngestionConfig()
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'ingestion' must be a mapping"
        )
    try:
        workers = int(
            raw.get("worker_processes", DEFAULT_INGESTION_WORKER_PROCESSES)
        )
    except (TypeError, ValueError) as e:
        raise StartupError(
            f"Config file '{config_path}': 'ingestion.worker_processes' "
            "must be an integer"
        ) from e
    if workers < 1:
        raise StartupError(
            f"Config file '{config_path}': 'ingestion.worker_processes' "
            "must be >= 1"
        )
    return IngestionConfig(worker_processes=workers)


@dataclass
class ReplicationConfig:
    """Catalog change-log replication settings."""

    enabled: bool = DEFAULT_REPLICATION_ENABLED
    role: str = DEFAULT_REPLICATION_ROLE
    cluster_id: str = DEFAULT_REPLICATION_CLUSTER_ID
    node_id: str = ""
    primary_url: str = ""
    token: str = ""
    poll_interval_ms: int = DEFAULT_REPLICATION_POLL_INTERVAL_MS
    wait_ms: int = DEFAULT_REPLICATION_WAIT_MS
    batch_size: int = DEFAULT_REPLICATION_BATCH_SIZE
    verify_files: bool = DEFAULT_REPLICATION_VERIFY_FILES


def _bool_value(data: dict, key: str, default: bool, config_path) -> bool:
    raw = data.get(key, default)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    raise StartupError(
        f"Config file '{config_path}': '{key}' must be a boolean"
    )


def _replication_config(data: dict, config_path) -> ReplicationConfig:
    raw = data.get("replication")
    if raw is None:
        return ReplicationConfig()
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'replication' must be a mapping"
        )

    enabled = _bool_value(raw, "enabled", DEFAULT_REPLICATION_ENABLED, config_path)
    role = str(raw.get("role") or DEFAULT_REPLICATION_ROLE).strip().lower()
    if role not in ("primary", "replica"):
        raise StartupError(
            f"Config file '{config_path}': 'replication.role' must be "
            "'primary' or 'replica'"
        )

    cluster_id = str(
        raw.get("cluster_id") or DEFAULT_REPLICATION_CLUSTER_ID
    ).strip()
    if not cluster_id:
        raise StartupError(
            f"Config file '{config_path}': 'replication.cluster_id' "
            "must be a non-empty string"
        )

    node_id = str(raw.get("node_id") or socket.gethostname()).strip()
    if not node_id:
        raise StartupError(
            f"Config file '{config_path}': 'replication.node_id' "
            "must be a non-empty string"
        )

    primary_url = str(raw.get("primary_url") or "").strip().rstrip("/")
    if primary_url and not primary_url.startswith(("grpc://", "grpc+tls://")):
        raise StartupError(
            f"Config file '{config_path}': 'replication.primary_url' must "
            "be a grpc:// or grpc+tls:// Flight URI"
        )
    token = str(raw.get("token") or "")
    try:
        poll_interval_ms = int(
            raw.get("poll_interval_ms", DEFAULT_REPLICATION_POLL_INTERVAL_MS)
        )
        wait_ms = int(raw.get("wait_ms", DEFAULT_REPLICATION_WAIT_MS))
        batch_size = int(
            raw.get("batch_size", DEFAULT_REPLICATION_BATCH_SIZE)
        )
    except (TypeError, ValueError) as exc:
        raise StartupError(
            f"Config file '{config_path}': replication intervals and "
            "batch_size must be integers"
        ) from exc
    if poll_interval_ms < 10:
        raise StartupError(
            f"Config file '{config_path}': 'replication.poll_interval_ms' "
            "must be >= 10"
        )
    if wait_ms < 0:
        raise StartupError(
            f"Config file '{config_path}': 'replication.wait_ms' must be >= 0"
        )
    if batch_size < 1:
        raise StartupError(
            f"Config file '{config_path}': 'replication.batch_size' must be >= 1"
        )

    if enabled and not token:
        raise StartupError(
            f"Config file '{config_path}': 'replication.token' is required "
            "when replication is enabled"
        )
    if enabled and role == "replica" and not primary_url:
        raise StartupError(
            f"Config file '{config_path}': 'replication.primary_url' is "
            "required for a replica"
        )

    return ReplicationConfig(
        enabled=enabled,
        role=role,
        cluster_id=cluster_id,
        node_id=node_id,
        primary_url=primary_url,
        token=token,
        poll_interval_ms=poll_interval_ms,
        wait_ms=wait_ms,
        batch_size=batch_size,
        verify_files=_bool_value(
            raw,
            "verify_files",
            DEFAULT_REPLICATION_VERIFY_FILES,
            config_path,
        ),
    )


@dataclass
class MetricsConfig:
    """Prometheus exporter settings."""

    enabled: bool = DEFAULT_METRICS_ENABLED
    host: str = DEFAULT_METRICS_HOST
    port: int = DEFAULT_METRICS_PORT
    token: str = ""


@dataclass
class S3Config:
    """Read-only S3 access for external parquet tables.

    Credentials can also come from the standard AWS credential chain when
    access_key_id is empty. Prefer environment/IAM over a YAML file.
    """

    enabled: bool = DEFAULT_S3_ENABLED
    region: str = DEFAULT_S3_REGION
    endpoint: str = DEFAULT_S3_ENDPOINT
    access_key_id: str = DEFAULT_S3_ACCESS_KEY_ID
    secret_access_key: str = DEFAULT_S3_SECRET_ACCESS_KEY
    session_token: str = DEFAULT_S3_SESSION_TOKEN
    url_style: str = DEFAULT_S3_URL_STYLE
    use_ssl: bool = DEFAULT_S3_USE_SSL
    install_extension: bool = DEFAULT_S3_INSTALL_EXTENSION


@dataclass
class ProfilingConfig:
    """Bounded query-profile storage and collection controls."""

    enabled: bool = DEFAULT_PROFILING_ENABLED
    directory: str = DEFAULT_QUERY_LOG_DIRECTORY
    retention_days: int = DEFAULT_PROFILING_RETENTION_DAYS
    max_query_chars: int = DEFAULT_PROFILING_MAX_QUERY_CHARS
    max_file_mb: int = DEFAULT_PROFILING_MAX_FILE_MB
    queue_size: int = DEFAULT_PROFILING_QUEUE_SIZE
    flush_interval_seconds: float = DEFAULT_PROFILING_FLUSH_INTERVAL_SECONDS
    sample_rate: float = DEFAULT_PROFILING_SAMPLE_RATE
    slow_threshold_ms: float = DEFAULT_PROFILING_SLOW_THRESHOLD_MS
    plan_mode: str = DEFAULT_PROFILING_PLAN_MODE


@dataclass
class QueryLogConfig:
    """Structured SQL query log with age-based retention."""

    enabled: bool = DEFAULT_QUERY_LOG_ENABLED
    directory: str = DEFAULT_QUERY_LOG_DIRECTORY
    retention_days: int = DEFAULT_QUERY_LOG_RETENTION_DAYS
    max_query_chars: int = DEFAULT_QUERY_LOG_MAX_QUERY_CHARS
    max_file_mb: int = DEFAULT_QUERY_LOG_MAX_FILE_MB
    queue_size: int = DEFAULT_QUERY_LOG_QUEUE_SIZE
    flush_interval_seconds: float = DEFAULT_QUERY_LOG_FLUSH_INTERVAL_SECONDS


def _query_log_config(data: dict, config_path) -> QueryLogConfig:
    raw = data.get("query_log")
    if raw is None:
        return QueryLogConfig()
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'query_log' must be a mapping"
        )

    def _int(key: str, default: int, minimum: int) -> int:
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError) as exc:
            raise StartupError(
                f"Config file '{config_path}': "
                f"'query_log.{key}' must be an integer"
            ) from exc
        if value < minimum:
            raise StartupError(
                f"Config file '{config_path}': "
                f"'query_log.{key}' must be >= {minimum}"
            )
        return value

    enabled = raw.get("enabled", DEFAULT_QUERY_LOG_ENABLED)
    if not isinstance(enabled, bool):
        raise StartupError(
            f"Config file '{config_path}': "
            "'query_log.enabled' must be a boolean"
        )

    directory = raw.get("directory", DEFAULT_QUERY_LOG_DIRECTORY)
    if not isinstance(directory, str) or not directory.strip():
        raise StartupError(
            f"Config file '{config_path}': "
            "'query_log.directory' must be a non-empty string"
        )

    try:
        flush_interval = float(
            raw.get(
                "flush_interval_seconds",
                DEFAULT_QUERY_LOG_FLUSH_INTERVAL_SECONDS,
            )
        )
    except (TypeError, ValueError) as exc:
        raise StartupError(
            f"Config file '{config_path}': "
            "'query_log.flush_interval_seconds' must be a number"
        ) from exc
    if flush_interval <= 0:
        raise StartupError(
            f"Config file '{config_path}': "
            "'query_log.flush_interval_seconds' must be > 0"
        )

    return QueryLogConfig(
        enabled=enabled,
        directory=directory,
        retention_days=_int(
            "retention_days",
            DEFAULT_QUERY_LOG_RETENTION_DAYS,
            0,
        ),
        max_query_chars=_int(
            "max_query_chars",
            DEFAULT_QUERY_LOG_MAX_QUERY_CHARS,
            1,
        ),
        max_file_mb=_int(
            "max_file_mb",
            DEFAULT_QUERY_LOG_MAX_FILE_MB,
            1,
        ),
        queue_size=_int(
            "queue_size",
            DEFAULT_QUERY_LOG_QUEUE_SIZE,
            1,
        ),
        flush_interval_seconds=flush_interval,
    )


def _profiling_config(data: dict, config_path, query_log: QueryLogConfig) -> ProfilingConfig:
    raw = data.get("profiling")
    if raw is None:
        return ProfilingConfig(directory=query_log.directory)
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'profiling' must be a mapping"
        )

    def _int(key: str, default: int, minimum: int) -> int:
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError) as exc:
            raise StartupError(
                f"Config file '{config_path}': "
                f"'profiling.{key}' must be an integer"
            ) from exc
        if value < minimum:
            raise StartupError(
                f"Config file '{config_path}': "
                f"'profiling.{key}' must be >= {minimum}"
            )
        return value

    def _float(key: str, default: float, minimum: float, maximum: float | None = None) -> float:
        try:
            value = float(raw.get(key, default))
        except (TypeError, ValueError) as exc:
            raise StartupError(
                f"Config file '{config_path}': "
                f"'profiling.{key}' must be a number"
            ) from exc
        if value < minimum or (maximum is not None and value > maximum):
            upper = f" and <= {maximum}" if maximum is not None else ""
            raise StartupError(
                f"Config file '{config_path}': "
                f"'profiling.{key}' must be >= {minimum}{upper}"
            )
        return value

    enabled = raw.get("enabled", DEFAULT_PROFILING_ENABLED)
    if not isinstance(enabled, bool):
        raise StartupError(
            f"Config file '{config_path}': 'profiling.enabled' must be a boolean"
        )
    directory = raw.get("directory", query_log.directory)
    if not isinstance(directory, str) or not directory.strip():
        raise StartupError(
            f"Config file '{config_path}': "
            "'profiling.directory' must be a non-empty string"
        )
    flush_interval = _float(
        "flush_interval_seconds",
        DEFAULT_PROFILING_FLUSH_INTERVAL_SECONDS,
        0.001,
    )
    plan_mode = str(raw.get("plan_mode", DEFAULT_PROFILING_PLAN_MODE)).lower()
    if plan_mode not in PROFILING_PLAN_MODES:
        raise StartupError(
            f"Config file '{config_path}': 'profiling.plan_mode' must be "
            + ", ".join(PROFILING_PLAN_MODES)
        )
    return ProfilingConfig(
        enabled=enabled,
        directory=directory,
        retention_days=_int(
            "retention_days",
            DEFAULT_PROFILING_RETENTION_DAYS,
            0,
        ),
        max_query_chars=_int(
            "max_query_chars",
            DEFAULT_PROFILING_MAX_QUERY_CHARS,
            1,
        ),
        max_file_mb=_int(
            "max_file_mb",
            DEFAULT_PROFILING_MAX_FILE_MB,
            1,
        ),
        queue_size=_int(
            "queue_size",
            DEFAULT_PROFILING_QUEUE_SIZE,
            1,
        ),
        flush_interval_seconds=flush_interval,
        sample_rate=_float(
            "sample_rate",
            DEFAULT_PROFILING_SAMPLE_RATE,
            0.0,
            1.0,
        ),
        slow_threshold_ms=_float(
            "slow_threshold_ms",
            DEFAULT_PROFILING_SLOW_THRESHOLD_MS,
            0.0,
        ),
        plan_mode=plan_mode,
    )


@dataclass
class DuckDbExtensionsConfig:
    """Administrator-selected DuckDB extensions loaded into every session.

    ``enabled`` is an allowlist and an auto-load list.  SQL users cannot issue
    DuckDB INSTALL/LOAD; binaries must already be installed or fetched by the
    server startup path when ``install`` is enabled.
    """

    enabled: list[str] = field(default_factory=list)
    install: bool = DEFAULT_DUCKDB_EXTENSIONS_INSTALL
    directory: str = DEFAULT_DUCKDB_EXTENSIONS_DIRECTORY


def _duckdb_extensions_config(
    data: dict, config_path
) -> DuckDbExtensionsConfig:
    raw = data.get("duckdb_extensions")
    if raw is None:
        return DuckDbExtensionsConfig()
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': "
            "'duckdb_extensions' must be a mapping"
        )

    try:
        enabled = normalize_extension_names(
            raw.get("enabled", list(DEFAULT_DUCKDB_EXTENSIONS_ENABLED))
        )
    except ValueError as exc:
        raise StartupError(
            f"Config file '{config_path}': {exc}"
        ) from exc

    install = raw.get("install", DEFAULT_DUCKDB_EXTENSIONS_INSTALL)
    if isinstance(install, str):
        install = install.strip().lower() in ("1", "true", "yes", "on")
    elif not isinstance(install, bool):
        raise StartupError(
            f"Config file '{config_path}': "
            "'duckdb_extensions.install' must be a boolean"
        )

    directory = raw.get(
        "directory", DEFAULT_DUCKDB_EXTENSIONS_DIRECTORY
    )
    if not isinstance(directory, str):
        raise StartupError(
            f"Config file '{config_path}': "
            "'duckdb_extensions.directory' must be a string"
        )

    return DuckDbExtensionsConfig(
        enabled=enabled,
        install=bool(install),
        directory=directory.strip(),
    )


def _s3_config(data: dict) -> S3Config:
    raw = data.get("s3")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise StartupError("Config: 's3' must be a mapping")

    enabled = raw.get("enabled", DEFAULT_S3_ENABLED)
    env_enabled = os.environ.get("MDTPDB_S3_ENABLED")
    if env_enabled is not None:
        enabled = env_enabled.strip().lower() in ("1", "true", "yes", "on")

    def _str(env: str, key: str, default: str) -> str:
        value = os.environ.get(env, raw.get(key, default))
        return str(value or "")

    url_style = _str(
        "MDTPDB_S3_URL_STYLE", "url_style", DEFAULT_S3_URL_STYLE
    ).lower()
    if url_style not in ("vhost", "path"):
        raise StartupError("Config: 's3.url_style' must be vhost or path")

    use_ssl = raw.get("use_ssl", DEFAULT_S3_USE_SSL)
    env_ssl = os.environ.get("MDTPDB_S3_USE_SSL")
    if env_ssl is not None:
        use_ssl = env_ssl.strip().lower() in ("1", "true", "yes", "on")

    install_extension = raw.get(
        "install_extension", DEFAULT_S3_INSTALL_EXTENSION
    )
    env_install = os.environ.get("MDTPDB_S3_INSTALL_EXTENSION")
    if env_install is not None:
        install_extension = env_install.strip().lower() in ("1", "true", "yes", "on")

    return S3Config(
        enabled=bool(enabled),
        region=_str("MDTPDB_S3_REGION", "region", DEFAULT_S3_REGION),
        endpoint=_str("MDTPDB_S3_ENDPOINT", "endpoint", DEFAULT_S3_ENDPOINT),
        access_key_id=_str(
            "MDTPDB_S3_ACCESS_KEY_ID", "access_key_id", DEFAULT_S3_ACCESS_KEY_ID
        ),
        secret_access_key=_str(
            "MDTPDB_S3_SECRET_ACCESS_KEY",
            "secret_access_key",
            DEFAULT_S3_SECRET_ACCESS_KEY,
        ),
        session_token=_str(
            "MDTPDB_S3_SESSION_TOKEN", "session_token", DEFAULT_S3_SESSION_TOKEN
        ),
        url_style=url_style,
        use_ssl=bool(use_ssl),
        install_extension=bool(install_extension),
    )


@dataclass
class TLSConfig:
    """Server-side TLS for PG, Flight and the metrics endpoint."""

    enabled: bool = DEFAULT_TLS_ENABLED
    cert_file: str = DEFAULT_TLS_CERT_FILE
    key_file: str = DEFAULT_TLS_KEY_FILE
    ca_file: str = DEFAULT_TLS_CA_FILE

    def validate(self) -> None:
        if not self.enabled:
            return
        if not self.cert_file or not self.key_file:
            raise StartupError(
                "TLS is enabled but tls.cert_file / tls.key_file are not set"
            )
        for label, path in (
            ("certificate", self.cert_file),
            ("private key", self.key_file),
        ):
            candidate = Path(path)
            if not candidate.is_file():
                raise StartupError(f"TLS {label} not found: {path}")
        if self.ca_file and not Path(self.ca_file).is_file():
            raise StartupError(f"TLS CA file not found: {self.ca_file}")


def _tls_config(data: dict) -> TLSConfig:
    raw = data.get("tls")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise StartupError("Config: 'tls' must be a mapping")

    enabled = raw.get("enabled", DEFAULT_TLS_ENABLED)
    env_enabled = os.environ.get("MDTPDB_TLS_ENABLED")
    if env_enabled is not None:
        enabled = env_enabled.strip().lower() in ("1", "true", "yes", "on")

    cert_file = os.environ.get(
        "MDTPDB_TLS_CERT", raw.get("cert_file", DEFAULT_TLS_CERT_FILE)
    )
    key_file = os.environ.get(
        "MDTPDB_TLS_KEY", raw.get("key_file", DEFAULT_TLS_KEY_FILE)
    )
    ca_file = os.environ.get(
        "MDTPDB_TLS_CA", raw.get("ca_file", DEFAULT_TLS_CA_FILE)
    )

    tls = TLSConfig(
        enabled=bool(enabled),
        cert_file=str(cert_file or ""),
        key_file=str(key_file or ""),
        ca_file=str(ca_file or ""),
    )
    tls.validate()
    return tls


def _metrics_config(data: dict, config_path) -> MetricsConfig:
    raw = data.get("metrics")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise StartupError(
            f"Config file '{config_path}': 'metrics' must be a mapping"
        )

    enabled = raw.get("enabled", DEFAULT_METRICS_ENABLED)
    env_enabled = os.environ.get("MDTPDB_METRICS_ENABLED")
    if env_enabled is not None:
        enabled = env_enabled.strip().lower() in ("1", "true", "yes", "on")

    host = os.environ.get("MDTPDB_METRICS_HOST", raw.get("host", DEFAULT_METRICS_HOST))
    if not isinstance(host, str) or not host:
        raise StartupError(
            f"Config file '{config_path}': 'metrics.host' must be a non-empty string"
        )

    token = os.environ.get("MDTPDB_METRICS_TOKEN", raw.get("token", ""))
    if token is not None and not isinstance(token, str):
        raise StartupError(
            f"Config file '{config_path}': 'metrics.token' must be a string"
        )

    raw_port = os.environ.get("MDTPDB_METRICS_PORT", raw.get("port", DEFAULT_METRICS_PORT))
    try:
        port = int(raw_port)
    except (TypeError, ValueError) as exc:
        raise StartupError(
            f"Config file '{config_path}': 'metrics.port' must be an integer"
        ) from exc
    if not 1 <= port <= 65535:
        raise StartupError(
            f"Config file '{config_path}': 'metrics.port' must be in 1..65535"
        )

    return MetricsConfig(
        enabled=bool(enabled),
        host=host,
        port=port,
        token=str(token or ""),
    )


def _as_port(data: dict, key: str, default: int) -> int:
    try:
        port = int(data.get(key, default))
    except (TypeError, ValueError) as e:
        raise StartupError(f"Config: '{key}' must be an integer") from e

    if not 1 <= port <= 65535:
        raise StartupError(f"Config: '{key}' must be in 1..65535 (got {port})")

    return port


@dataclass
class ServerConfig:
    """Two ports: Postgres wire (users) and Arrow Flight (data)."""

    metadata_db: str = DEFAULT_METADATA_DB
    metadata_template: str = DEFAULT_METADATA_TEMPLATE
    default_db_name: str = DEFAULT_DB_NAME
    default_db_path: str = DEFAULT_DB_PATH
    snapshot_registry: str = DEFAULT_SNAPSHOT_REGISTRY
    temp_root: str = DEFAULT_TEMP_ROOT
    host: str = DEFAULT_HOST
    pg_port: int = DEFAULT_PG_PORT
    flight_port: int = DEFAULT_FLIGHT_PORT
    compaction: CompactionConfig = field(default_factory=CompactionConfig)
    parquet: ParquetConfig = field(default_factory=ParquetConfig)
    dml: DmlConfig = field(default_factory=DmlConfig)
    workers: WorkersConfig = field(default_factory=WorkersConfig)
    ingestion: IngestionConfig = field(default_factory=IngestionConfig)
    sessions: SessionsConfig = field(default_factory=SessionsConfig)
    metrics: MetricsConfig = field(default_factory=MetricsConfig)
    tls: TLSConfig = field(default_factory=TLSConfig)
    s3: S3Config = field(default_factory=S3Config)
    duckdb_extensions: DuckDbExtensionsConfig = field(
        default_factory=DuckDbExtensionsConfig
    )
    query_log: QueryLogConfig = field(default_factory=QueryLogConfig)
    profiling: ProfilingConfig = field(default_factory=ProfilingConfig)
    read_only: bool = False
    replication: ReplicationConfig = field(
        default_factory=ReplicationConfig
    )

    @property
    def flight_location(self) -> str:
        scheme = "grpc+tls" if self.tls.enabled else "grpc"
        return f"{scheme}://{self.host}:{self.flight_port}"

    @classmethod
    def load(cls, path: str = DEFAULT_CONFIG_PATH) -> "ServerConfig":
        config_path = Path(path)

        try:
            exists = config_path.exists()
        except OSError as e:
            raise StartupError(
                f"Cannot access config path '{config_path}': {e}"
            ) from e

        if not exists:
            log.info("Config file '%s' not found, using defaults", config_path)
            return cls()

        if not config_path.is_file():
            raise StartupError(
                f"Config path '{config_path}' exists but is not a file"
            )

        try:
            with config_path.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except PermissionError as e:
            raise StartupError(
                f"No permission to read config file '{config_path}'"
            ) from e
        except OSError as e:
            raise StartupError(
                f"Cannot read config file '{config_path}': {e}"
            ) from e
        except yaml.YAMLError as e:
            raise StartupError(
                f"Config file '{config_path}' is not valid YAML: {e}"
            ) from e

        if not isinstance(data, dict):
            raise StartupError(
                f"Config file '{config_path}' must contain a YAML mapping "
                f"(got {type(data).__name__})"
            )

        host = data.get("host", DEFAULT_HOST)
        if not isinstance(host, str) or not host:
            raise StartupError(
                f"Config file '{config_path}': 'host' must be a non-empty string"
            )

        def _string(key: str, default: str) -> str:
            value = data.get(key, default)
            if not isinstance(value, str) or not value:
                raise StartupError(
                    f"Config file '{config_path}': '{key}' must be a non-empty string"
                )
            return value

        metadata_db = _string("metadata_db", DEFAULT_METADATA_DB)
        metadata_template = _string("metadata_template", DEFAULT_METADATA_TEMPLATE)
        default_db_name = _string("default_db_name", DEFAULT_DB_NAME)
        default_db_path = _string("default_db_path", DEFAULT_DB_PATH)
        snapshot_registry = _string(
            "snapshot_registry",
            DEFAULT_SNAPSHOT_REGISTRY,
        )
        temp_root = _string("temp_root", DEFAULT_TEMP_ROOT)
        replication = _replication_config(data, config_path)
        read_only = _bool_value(data, "read_only", False, config_path)

        # Backward compatibility: the old name of the single port.
        if "flight_port" in data:
            flight_port = _as_port(data, "flight_port", DEFAULT_FLIGHT_PORT)
        else:
            flight_port = _as_port(data, "port", DEFAULT_FLIGHT_PORT)

        query_log_config = _query_log_config(data, config_path)
        profiling_config = _profiling_config(
            data, config_path, query_log_config
        )
        return cls(
            metadata_db=metadata_db,
            metadata_template=metadata_template,
            default_db_name=default_db_name,
            default_db_path=default_db_path,
            snapshot_registry=snapshot_registry,
            temp_root=temp_root,
            host=host,
            pg_port=_as_port(data, "pg_port", DEFAULT_PG_PORT),
            flight_port=flight_port,
            compaction=_compaction_config(data, config_path),
            parquet=_parquet_config(data, config_path),
            dml=_dml_config(data, config_path),
            workers=_workers_config(data, config_path),
            ingestion=_ingestion_config(data, config_path),
            sessions=_sessions_config(data, config_path),
            metrics=_metrics_config(data, config_path),
            tls=_tls_config(data),
            s3=_s3_config(data),
            duckdb_extensions=_duckdb_extensions_config(data, config_path),
            query_log=query_log_config,
            profiling=profiling_config,
            read_only=read_only,
            replication=replication,
        )
