from mdtpdb.protocols.postgres.parsing import (
    _is_client_setting,
    _is_duckdb_explain_setting,
    _show_setting,
)


def test_client_settings_are_noops():
    assert _is_client_setting("SET application_name = 'DBeaver'")
    assert _is_client_setting("SET extra_float_digits = 3")
    assert _is_client_setting("SET search_path = public")
    assert _is_client_setting("SET TIME ZONE = 'UTC'")
    assert _is_client_setting("SET statement_timeout = 0")


def test_duckdb_settings_are_not_intercepted():
    assert not _is_client_setting("SET threads = 2")
    assert not _is_client_setting("SET memory_limit = '2GB'")
    assert not _is_client_setting("SET mdp_threads = 2")


def test_non_set_statements_are_not_intercepted():
    assert not _is_client_setting("SELECT 1")
    assert not _is_client_setting("BEGIN")


def test_dbeaver_show_settings():
    assert _show_setting("SHOW standard_conforming_strings") == (
        "standard_conforming_strings",
        "on",
    )
    assert _show_setting("show transaction isolation level") == (
        "transaction_isolation",
        "read committed",
    )
    assert _show_setting("SHOW search_path") == ("search_path", "public")
    assert _show_setting("SHOW unknown_setting") is None


def test_plain_dml_detection():
    from mdtpdb.protocols.postgres.handlers.session import _is_plain_dml

    assert _is_plain_dml("INSERT INTO t VALUES (1)")
    assert _is_plain_dml("UPDATE t SET x = 1")
    assert _is_plain_dml("DELETE FROM t")
    assert not _is_plain_dml("INSERT INTO t VALUES (1) RETURNING id")
    assert not _is_plain_dml("SELECT * FROM t")


def test_is_duckdb_explain_set_and_reset_are_parsed():
    assert _is_duckdb_explain_setting("SET is_duckdb_explain = true") == "true"
    assert _is_duckdb_explain_setting("SET is_duckdb_explain TO 'off'") == "off"
    assert _is_duckdb_explain_setting("SET SESSION is_duckdb_explain = 1") == "1"
    assert _is_duckdb_explain_setting("RESET is_duckdb_explain") == "false"
    assert _is_duckdb_explain_setting("SET threads = 2") is None
