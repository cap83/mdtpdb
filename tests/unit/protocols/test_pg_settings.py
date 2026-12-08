from mdtpdb.protocols.pg_server import _is_client_setting, _show_setting


def test_client_settings_are_noops():
    assert _is_client_setting("SET application_name = 'DBeaver'")
    assert _is_client_setting("SET extra_float_digits = 3")
    assert _is_client_setting("SET search_path = public")
    assert _is_client_setting("SET TIME ZONE = 'UTC'")
    assert _is_client_setting("SET statement_timeout = 0")


def test_duckdb_settings_are_not_intercepted():
    assert not _is_client_setting("SET threads = 2")
    assert not _is_client_setting("SET memory_limit = '2GB'")
    assert not _is_client_setting("SET mdtpdb_threads = 2")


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
