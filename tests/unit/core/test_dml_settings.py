from types import SimpleNamespace

from mdtpdb.dml.scheduler.settings import read_dml_runtime_settings
from mdtpdb.runtime.rpc_timeouts import dml_rpc_timeout_ms


def _config():
    return SimpleNamespace(
        queue_size=100,
        group_fsync=False,
        group_fsync_window_ms=5.0,
        group_fsync_max_records=256,
        group_fsync_max_bytes=1024,
        insert_batch_jobs=64,
        insert_batch_wait_ms=250.0,
        max_parallel_workers=4,
        worker_memory_mb=512,
        worker_threads=1,
        worker_timeout_seconds=86400,
        file_prefilter=True,
    )


def test_defaults_come_from_config():
    settings = read_dml_runtime_settings(_config(), environ={})
    assert settings.queue_size == 100
    assert settings.group_fsync is False
    assert settings.group_fsync_window_ms == 5.0
    assert settings.group_fsync_max_records == 256
    assert settings.group_fsync_max_bytes == 1024
    assert settings.insert_batch_jobs == 64
    assert settings.insert_batch_wait_ms == 250.0
    assert settings.max_parallel_workers == 4
    assert settings.worker_memory_mb == 512
    assert settings.worker_threads == 1
    assert settings.worker_timeout_seconds == 86400
    assert settings.file_prefilter is True


def test_environment_overrides_config():
    settings = read_dml_runtime_settings(
        _config(),
        environ={
            "MDTPDB_DML_QUEUE_SIZE": "7",
            "MDTPDB_DML_GROUP_FSYNC": "yes",
            "MDTPDB_DML_GROUP_FSYNC_WINDOW_MS": "1.5",
            "MDTPDB_DML_GROUP_FSYNC_MAX_RECORDS": "9",
            "MDTPDB_DML_GROUP_FSYNC_MAX_BYTES": "99",
            "MDTPDB_DML_INSERT_BATCH_JOBS": "3",
            "MDTPDB_DML_INSERT_BATCH_WAIT_MS": "2.5",
            "MDTPDB_DML_MAX_PARALLEL_WORKERS": "8",
            "MDTPDB_DML_WORKER_MEMORY_MB": "768",
            "MDTPDB_DML_WORKER_THREADS": "2",
            "MDTPDB_DML_WORKER_TIMEOUT_SECONDS": "3600",
            "MDTPDB_DML_FILE_PREFILTER": "false",
        },
    )
    assert settings.queue_size == 7
    assert settings.group_fsync is True
    assert settings.group_fsync_window_ms == 1.5
    assert settings.group_fsync_max_records == 9
    assert settings.group_fsync_max_bytes == 99
    assert settings.insert_batch_jobs == 3
    assert settings.insert_batch_wait_ms == 2.5
    assert settings.max_parallel_workers == 8
    assert settings.worker_memory_mb == 768
    assert settings.worker_threads == 2
    assert settings.worker_timeout_seconds == 3600
    assert settings.file_prefilter is False


def test_dml_rpc_timeout_tracks_worker_deadline():
    assert dml_rpc_timeout_ms(
        SimpleNamespace(worker_timeout_seconds=86400)
    ) == (86400 + 60) * 1000
    assert dml_rpc_timeout_ms(
        SimpleNamespace(worker_timeout_seconds=3600)
    ) == 3660 * 1000
    assert dml_rpc_timeout_ms(
        SimpleNamespace(worker_timeout_seconds=0)
    ) == -1


def test_invalid_numeric_values_fall_back_to_config():
    settings = read_dml_runtime_settings(
        _config(),
        environ={
            "MDTPDB_DML_QUEUE_SIZE": "not-an-int",
            "MDTPDB_DML_GROUP_FSYNC_WINDOW_MS": "bad",
            "MDTPDB_DML_INSERT_BATCH_WAIT_MS": "",
        },
    )
    assert settings.queue_size == 100
    assert settings.group_fsync_window_ms == 5.0
    assert settings.insert_batch_wait_ms == 250.0


def test_minimum_values_are_clamped():
    settings = read_dml_runtime_settings(
        _config(),
        environ={
            "MDTPDB_DML_QUEUE_SIZE": "0",
            "MDTPDB_DML_GROUP_FSYNC_WINDOW_MS": "-1",
            "MDTPDB_DML_GROUP_FSYNC_MAX_RECORDS": "0",
            "MDTPDB_DML_GROUP_FSYNC_MAX_BYTES": "0",
            "MDTPDB_DML_INSERT_BATCH_JOBS": "0",
            "MDTPDB_DML_INSERT_BATCH_WAIT_MS": "-1",
            "MDTPDB_DML_MAX_PARALLEL_WORKERS": "0",
            "MDTPDB_DML_WORKER_MEMORY_MB": "-1",
            "MDTPDB_DML_WORKER_THREADS": "-1",
            "MDTPDB_DML_WORKER_TIMEOUT_SECONDS": "-1",
            "MDTPDB_DML_FILE_PREFILTER": "0",
        },
    )
    assert settings.queue_size == 1
    assert settings.group_fsync_window_ms == 0.0
    assert settings.group_fsync_max_records == 1
    assert settings.group_fsync_max_bytes == 1
    assert settings.insert_batch_jobs == 1
    assert settings.insert_batch_wait_ms == 0.0
    assert settings.max_parallel_workers == 1
    assert settings.worker_memory_mb == 0
    assert settings.worker_threads == 0
    assert settings.worker_timeout_seconds == 0
    assert settings.file_prefilter is False
