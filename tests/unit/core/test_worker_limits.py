import duckdb

from mdtpdb.runtime.worker_limits import configure_duckdb_connection


def test_worker_limits_apply_duckdb_settings():
    connection = duckdb.connect(":memory:")
    try:
        before = connection.execute(
            "SELECT current_setting('memory_limit')"
        ).fetchone()[0]
        configure_duckdb_connection(
            connection,
            memory_limit_mb=256,
            threads=2,
        )
        memory = connection.execute(
            "SELECT current_setting('memory_limit')"
        ).fetchone()[0]
        threads = connection.execute(
            "SELECT current_setting('threads')"
        ).fetchone()[0]
    finally:
        connection.close()

    assert memory != before
    assert int(threads) == 2
