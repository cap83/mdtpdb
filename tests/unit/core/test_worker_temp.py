from pathlib import Path

import duckdb

from mdtpdb.runtime.worker_limits import (
    configure_duckdb_connection,
    make_worker_temp_directory,
    remove_worker_temp_directory,
)


def test_worker_temp_directory_is_created_below_temp_root(tmp_path):
    path = make_worker_temp_directory(str(tmp_path), "dml")

    assert path is not None
    assert path.is_dir()
    assert path.parent == tmp_path / "workers"
    assert path.name.startswith("dml-")

    remove_worker_temp_directory(path)
    assert not path.exists()


def test_worker_temp_directory_missing_root_is_noop():
    assert make_worker_temp_directory(None, "dml") is None
    remove_worker_temp_directory(None)


def test_configure_connection_sets_temp_directory(tmp_path):
    target = tmp_path / "spill"
    target.mkdir()
    connection = duckdb.connect(":memory:")
    try:
        configure_duckdb_connection(
            connection,
            temp_directory=str(target),
            memory_limit_mb=128,
            threads=2,
        )
        row = connection.execute(
            "SELECT current_setting('temp_directory'), "
            "current_setting('memory_limit'), current_setting('threads')"
        ).fetchone()
    finally:
        connection.close()

    assert Path(row[0]) == target
    assert "MiB" in row[1]
    assert int(row[2]) == 2
