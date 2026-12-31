import pytest

from mdtpdb.runtime.config import (
    DEFAULT_COMPACTION_MERGE_MEMORY_MB,
    DEFAULT_COMPACTION_MERGE_THREADS,
    DEFAULT_COMPACTION_MIN_FILES,
    DEFAULT_DML_INSERT_BATCH_JOBS,
    DEFAULT_DML_INSERT_BATCH_WAIT_MS,
    DEFAULT_DML_FILE_PREFILTER,
    DEFAULT_DML_GROUP_FSYNC,
    DEFAULT_DML_GROUP_FSYNC_MAX_BYTES,
    DEFAULT_DML_GROUP_FSYNC_MAX_RECORDS,
    DEFAULT_DML_GROUP_FSYNC_WINDOW_MS,
    DEFAULT_DML_MAX_PARALLEL_WORKERS,
    DEFAULT_DML_QUEUE_SIZE,
    DEFAULT_DML_WORKER_MEMORY_MB,
    DEFAULT_DML_WORKER_THREADS,
    DEFAULT_DML_WORKER_TIMEOUT_SECONDS,
    DEFAULT_FLIGHT_PORT,
    DEFAULT_HOST,
    DEFAULT_INGESTION_WORKER_PROCESSES,
    DEFAULT_METADATA_DB,
    DEFAULT_PG_PORT,
    DEFAULT_WORKER_PROCESS_MEMORY_MB,
    ServerConfig,
)
from mdtpdb.runtime.errors import StartupError


def write_config(workdir, text: str) -> str:
    path = workdir / "server.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_defaults_when_file_missing(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.metadata_db == DEFAULT_METADATA_DB
    assert cfg.host == DEFAULT_HOST
    assert cfg.pg_port == DEFAULT_PG_PORT
    assert cfg.flight_port == DEFAULT_FLIGHT_PORT


def test_two_ports_and_flight_location(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "metadata_db: data/x.db\n"
            "host: 127.0.0.1\n"
            "pg_port: 6432\n"
            "flight_port: 9815\n",
        )
    )

    assert cfg.metadata_db == "data/x.db"
    assert cfg.pg_port == 6432
    assert cfg.flight_port == 9815
    assert cfg.flight_location == "grpc://127.0.0.1:9815"


def test_legacy_single_port_maps_to_flight(workdir):
    cfg = ServerConfig.load(write_config(workdir, "port: 9915\n"))

    assert cfg.flight_port == 9915
    assert cfg.pg_port == DEFAULT_PG_PORT


def test_port_must_be_integer(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "pg_port: not-a-number\n"))


def test_port_must_be_in_range(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "pg_port: 70000\n"))


def test_invalid_yaml_is_a_startup_error(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "pg_port: [\n"))


def test_host_must_be_non_empty(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "host: ''\n"))


def test_compaction_defaults(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.compaction.enabled is True
    assert cfg.compaction.min_files == DEFAULT_COMPACTION_MIN_FILES
    assert cfg.compaction.merge_memory_mb == DEFAULT_COMPACTION_MERGE_MEMORY_MB
    assert cfg.compaction.merge_threads == DEFAULT_COMPACTION_MERGE_THREADS


def test_compaction_is_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "compaction:\n"
            "  enabled: false\n"
            "  interval_seconds: 5\n"
            "  min_file_size_mb: 1\n"
            "  min_files: 3\n"
            "  target_file_size_mb: 64\n"
            "  grace_seconds: 0\n"
            "  max_run_seconds: 7\n"
            "  max_batch_seconds: 3\n"
            "  merge_memory_mb: 768\n"
            "  merge_threads: 2\n"
            "  defer_if_dml_pending: false\n",
        )
    )

    assert cfg.compaction.enabled is False
    assert cfg.compaction.interval_seconds == 5
    assert cfg.compaction.min_file_size_mb == 1
    assert cfg.compaction.min_files == 3
    assert cfg.compaction.target_file_size_mb == 64
    assert cfg.compaction.grace_seconds == 0
    assert cfg.compaction.max_run_seconds == 7
    assert cfg.compaction.max_batch_seconds == 3
    assert cfg.compaction.merge_memory_mb == 768
    assert cfg.compaction.merge_threads == 2
    assert cfg.compaction.defer_if_dml_pending is False


def test_compaction_min_files_range(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "compaction:\n  min_files: 1\n"))


def test_compaction_enabled_must_be_boolean(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "compaction:\n  enabled: yes-please\n")
        )


def test_sessions_idle_defaults(workdir):
    cfg = ServerConfig.load(write_config(workdir, "default_db_path: data/main"))

    assert cfg.sessions.idle_timeout_seconds == 900


def test_sessions_idle_overrides(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "default_db_path: data/main\n"
            "sessions:\n"
            "  idle_timeout_seconds: 30\n",
        )
    )

    assert cfg.sessions.idle_timeout_seconds == 30


def test_temp_root_defaults_and_overrides(workdir):
    cfg = ServerConfig.load(write_config(workdir, "default_db_path: data/main"))
    assert cfg.temp_root == "data/tmp"

    cfg = ServerConfig.load(
        write_config(workdir, "temp_root: /var/lib/mdtpdb/tmp\n")
    )
    assert cfg.temp_root == "/var/lib/mdtpdb/tmp"

    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "temp_root: 42\n"))


def test_tls_requires_certificate_and_key(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "tls:\n  enabled: true\n"))


def test_tls_enables_tls_flight_location(workdir):
    cert = workdir / "cert.pem"
    key = workdir / "key.pem"
    cert.write_text("cert", encoding="utf-8")
    key.write_text("key", encoding="utf-8")

    cfg = ServerConfig.load(
        write_config(
            workdir,
            "host: 127.0.0.1\n"
            "flight_port: 9815\n"
            "tls:\n"
            "  enabled: true\n"
            f"  cert_file: {cert}\n"
            f"  key_file: {key}\n",
        )
    )

    assert cfg.tls.enabled is True
    assert cfg.flight_location == "grpc+tls://127.0.0.1:9815"


def test_s3_config_is_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "s3:\n"
            "  enabled: true\n"
            "  region: eu-central-1\n"
            "  endpoint: http://127.0.0.1:9000\n"
            "  url_style: path\n"
            "  use_ssl: false\n",
        )
    )

    assert cfg.s3.enabled is True
    assert cfg.s3.region == "eu-central-1"
    assert cfg.s3.endpoint == "http://127.0.0.1:9000"
    assert cfg.s3.url_style == "path"
    assert cfg.s3.use_ssl is False


def test_metrics_token_is_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(workdir, "metrics:\n  token: secret\n")
    )

    assert cfg.metrics.token == "secret"


def test_sessions_defaults(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.sessions.max_sessions == 50
    assert cfg.sessions.max_sessions_per_user == 0
    assert cfg.sessions.memory_per_session_mb == 0
    assert cfg.sessions.threads_per_session == 0
    assert cfg.sessions.max_active_operations == 0


def test_sessions_are_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "sessions:\n"
            "  max_sessions: 3\n"
            "  max_sessions_per_user: 2\n"
            "  memory_per_session_mb: 256\n"
            "  threads_per_session: 2\n",
        )
    )

    assert cfg.sessions.max_sessions == 3
    assert cfg.sessions.max_sessions_per_user == 2
    assert cfg.sessions.memory_per_session_mb == 256
    assert cfg.sessions.threads_per_session == 2
    assert cfg.sessions.max_active_operations == 0

    cfg = ServerConfig.load(
        write_config(
            workdir,
            "sessions:\n  max_active_operations: 2\n",
        )
    )
    assert cfg.sessions.max_active_operations == 2

    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "sessions:\n  max_active_operations: -1\n",
            )
        )


def test_sessions_max_sessions_must_be_positive(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "sessions:\n  max_sessions: 0\n"))


def test_sessions_max_sessions_per_user_must_be_non_negative(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "sessions:\n  max_sessions_per_user: -1\n")
        )


def test_sessions_must_be_mapping(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "sessions: 5\n"))


def test_ingestion_defaults_and_parsing(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))
    assert cfg.ingestion.worker_processes == DEFAULT_INGESTION_WORKER_PROCESSES

    cfg = ServerConfig.load(
        write_config(workdir, "ingestion:\n  worker_processes: 3\n")
    )
    assert cfg.ingestion.worker_processes == 3

    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "ingestion:\n  worker_processes: 0\n")
        )


def test_worker_process_memory_defaults_and_parsing(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))
    assert (
        cfg.workers.process_memory_mb
        == DEFAULT_WORKER_PROCESS_MEMORY_MB
    )

    cfg = ServerConfig.load(
        write_config(
            workdir,
            "workers:\n  process_memory_mb: 1536\n",
        )
    )
    assert cfg.workers.process_memory_mb == 1536

    cfg = ServerConfig.load(
        write_config(
            workdir,
            "workers:\n  cgroup_root: /sys/fs/cgroup/mdtpdb\n",
        )
    )
    assert cfg.workers.cgroup_root == "/sys/fs/cgroup/mdtpdb"
    assert cfg.workers.cgroup_memory_mb == 0

    cfg = ServerConfig.load(
        write_config(
            workdir,
            "workers:\n  cgroup_root: /sys/fs/cgroup/mdtpdb\n"
            "  cgroup_memory_mb: 8192\n",
        )
    )
    assert cfg.workers.cgroup_memory_mb == 8192

    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "workers:\n  process_memory_mb: -1\n",
            )
        )
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "workers:\n  cgroup_root: 5\n",
            )
        )
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "workers:\n  cgroup_memory_mb: -1\n",
            )
        )
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "workers: 5\n"))


def test_dml_defaults(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.dml.queue_size == DEFAULT_DML_QUEUE_SIZE
    assert cfg.dml.insert_batch_jobs == DEFAULT_DML_INSERT_BATCH_JOBS
    assert cfg.dml.insert_batch_wait_ms == DEFAULT_DML_INSERT_BATCH_WAIT_MS
    assert cfg.dml.max_parallel_workers == DEFAULT_DML_MAX_PARALLEL_WORKERS
    assert cfg.dml.worker_memory_mb == DEFAULT_DML_WORKER_MEMORY_MB
    assert cfg.dml.worker_threads == DEFAULT_DML_WORKER_THREADS
    assert cfg.dml.worker_threads == 4
    assert (
        cfg.dml.worker_timeout_seconds
        == DEFAULT_DML_WORKER_TIMEOUT_SECONDS
    )
    assert cfg.dml.file_prefilter is DEFAULT_DML_FILE_PREFILTER
    assert cfg.dml.group_fsync is DEFAULT_DML_GROUP_FSYNC
    assert cfg.dml.group_fsync_window_ms == DEFAULT_DML_GROUP_FSYNC_WINDOW_MS
    assert cfg.dml.group_fsync_max_records == DEFAULT_DML_GROUP_FSYNC_MAX_RECORDS
    assert cfg.dml.group_fsync_max_bytes == DEFAULT_DML_GROUP_FSYNC_MAX_BYTES


def test_dml_is_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "dml:\n"
            "  queue_size: 200\n"
            "  insert_batch_jobs: 128\n"
            "  insert_batch_wait_ms: 50\n"
            "  max_parallel_workers: 3\n"
            "  worker_memory_mb: 768\n"
            "  worker_threads: 2\n"
            "  worker_timeout_seconds: 3600\n"
            "  file_prefilter: false\n"
            "  group_fsync: true\n"
            "  group_fsync_window_ms: 12.5\n"
            "  group_fsync_max_records: 7\n"
            "  group_fsync_max_bytes: 4096\n",
        )
    )

    assert cfg.dml.queue_size == 200
    assert cfg.dml.insert_batch_jobs == 128
    assert cfg.dml.insert_batch_wait_ms == 50.0
    assert cfg.dml.max_parallel_workers == 3
    assert cfg.dml.worker_memory_mb == 768
    assert cfg.dml.worker_threads == 2
    assert cfg.dml.worker_timeout_seconds == 3600
    assert cfg.dml.file_prefilter is False
    assert cfg.dml.group_fsync is True
    assert cfg.dml.group_fsync_window_ms == 12.5
    assert cfg.dml.group_fsync_max_records == 7
    assert cfg.dml.group_fsync_max_bytes == 4096


def test_dml_must_be_mapping(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(write_config(workdir, "dml: 5\n"))


def test_dml_batch_jobs_must_be_positive(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "dml:\n  insert_batch_jobs: 0\n")
        )


def test_dml_wait_must_not_be_negative(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "dml:\n  insert_batch_wait_ms: -1\n")
        )


def test_compaction_defer_flag_must_be_boolean(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "compaction:\n  defer_if_dml_pending: maybe\n",
            )
        )

def test_duckdb_extensions_defaults(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.duckdb_extensions.enabled == []
    assert cfg.duckdb_extensions.install is False
    assert cfg.duckdb_extensions.directory == ""


def test_duckdb_extensions_are_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "duckdb_extensions:\n"
            "  enabled: [Excel, ' FTS ', excel]\n"
            "  install: true\n"
            "  directory: extensions\n",
        )
    )

    assert cfg.duckdb_extensions.enabled == ["excel", "fts"]
    assert cfg.duckdb_extensions.install is True
    assert cfg.duckdb_extensions.directory == "extensions"


def test_duckdb_extensions_reject_invalid_name(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "duckdb_extensions:\n  enabled: ['bad name']\n",
            )
        )


def test_query_log_defaults(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.query_log.enabled is True
    assert cfg.query_log.directory == "data/query_log"
    assert cfg.query_log.retention_days == 30
    assert cfg.query_log.max_query_chars == 65536
    assert cfg.query_log.max_file_mb == 64
    assert cfg.query_log.queue_size == 10000
    assert cfg.query_log.flush_interval_seconds == 1.0


def test_query_log_is_parsed(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "query_log:\n"
            "  enabled: false\n"
            "  directory: logs/query\n"
            "  retention_days: 7\n"
            "  max_query_chars: 4096\n"
            "  max_file_mb: 8\n"
            "  queue_size: 200\n"
            "  flush_interval_seconds: 0.25\n",
        )
    )

    assert cfg.query_log.enabled is False
    assert cfg.query_log.directory == "logs/query"
    assert cfg.query_log.retention_days == 7
    assert cfg.query_log.max_query_chars == 4096
    assert cfg.query_log.max_file_mb == 8
    assert cfg.query_log.queue_size == 200
    assert cfg.query_log.flush_interval_seconds == 0.25


def test_query_log_rejects_invalid_values(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(
                workdir,
                "query_log:\n  flush_interval_seconds: 0\n",
            )
        )

    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "query_log:\n  retention_days: -1\n")
        )


def test_duckdb_extensions_must_be_mapping(workdir):
    with pytest.raises(StartupError):
        ServerConfig.load(
            write_config(workdir, "duckdb_extensions: [excel]\n")
        )


def test_profiling_defaults(workdir):
    cfg = ServerConfig.load(str(workdir / "missing.yaml"))

    assert cfg.profiling.enabled is True
    assert cfg.profiling.directory == "data/query_log"
    assert cfg.profiling.retention_days == 7
    assert cfg.profiling.max_query_chars == 65536
    assert cfg.profiling.max_file_mb == 64
    assert cfg.profiling.queue_size == 10000
    assert cfg.profiling.flush_interval_seconds == 1.0
    assert cfg.profiling.sample_rate == 1.0
    assert cfg.profiling.slow_threshold_ms == 500.0
    assert cfg.profiling.plan_mode == "slow"


def test_profiling_is_parsed_and_follows_query_log_directory(workdir):
    cfg = ServerConfig.load(
        write_config(
            workdir,
            "query_log:\n"
            "  directory: logs/query\n"
            "profiling:\n"
            "  enabled: false\n"
            "  directory: logs/profiles\n"
            "  retention_days: 3\n"
            "  max_query_chars: 1024\n"
            "  max_file_mb: 8\n"
            "  queue_size: 50\n"
            "  flush_interval_seconds: 0.5\n"
            "  sample_rate: 0.25\n"
            "  slow_threshold_ms: 250\n"
            "  plan_mode: all\n",
        )
    )

    assert cfg.profiling.enabled is False
    assert cfg.profiling.directory == "logs/profiles"
    assert cfg.profiling.retention_days == 3
    assert cfg.profiling.max_query_chars == 1024
    assert cfg.profiling.max_file_mb == 8
    assert cfg.profiling.queue_size == 50
    assert cfg.profiling.flush_interval_seconds == 0.5
    assert cfg.profiling.sample_rate == 0.25
    assert cfg.profiling.slow_threshold_ms == 250
    assert cfg.profiling.plan_mode == "all"

    followed = ServerConfig.load(
        write_config(workdir, "query_log:\n  directory: logs/query\n")
    )
    assert followed.profiling.directory == "logs/query"


def test_profiling_rejects_invalid_values(workdir):
    for yaml_text in (
        "profiling:\n  sample_rate: 1.1\n",
        "profiling:\n  sample_rate: -0.1\n",
        "profiling:\n  plan_mode: expensive\n",
        "profiling:\n  retention_days: -1\n",
        "profiling:\n  flush_interval_seconds: 0\n",
    ):
        with pytest.raises(StartupError):
            ServerConfig.load(write_config(workdir, yaml_text))
