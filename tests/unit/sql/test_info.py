from types import SimpleNamespace

import duckdb
import pytest

from mdtpdb import __version__
from mdtpdb.sql.info import info_value, parse_info_call, parse_info_calls
from mdtpdb.sql.rewrite import RewriteError


def _server():
    refreshed = []

    class Server:
        config = SimpleNamespace(default_db_name="main")
        metadata_store = SimpleNamespace(version=7)

        @staticmethod
        def health():
            return {"uptime_seconds": 12.5}

        @staticmethod
        def is_superuser(user):
            return user == "admin"

        @staticmethod
        def refresh_metadata():
            refreshed.append(True)

    return Server(), refreshed


def test_parse_info_call():
    assert parse_info_call("SELECT mdp_version()") == ("mdp_version", None)
    assert parse_info_call("SELECT mdp_duckdb_version()") == (
        "mdp_duckdb_version", None
    )
    assert parse_info_call(
        "select mdp_current_user() as who;"
    ) == ("mdp_current_user", "who")
    assert parse_info_call("SELECT 1") is None
    assert parse_info_call("SELECT mdp_version(), 1") is None


def test_parse_multiple_info_calls():
    assert parse_info_calls(
        "SELECT mdp_version(), mdp_current_user() AS who"
    ) == [("mdp_version", None), ("mdp_current_user", "who")]
    assert parse_info_calls("SELECT 1, mdp_version()") is None
    assert parse_info_call(
        "SELECT mdp_version(), mdp_current_user()"
    ) is None


def test_info_values_from_session_and_server():
    server, refreshed = _server()
    values = {
        "mdp_version": __version__,
        "mdp_duckdb_version": duckdb.__version__,
        "mdp_session_id": "s-1",
        "pg_backend_pid": "s-1",
        "mdp_current_user": "admin",
        "mdp_current_database": "main",
        "mdp_current_schema": "public",
        "mdp_uptime_seconds": 12.5,
        "mdp_catalog_version": 7,
        "mdp_is_superuser": True,
    }
    for name, expected in values.items():
        assert info_value(
            server,
            name,
            user="admin",
            database=None,
            schema=None,
            session_id="s-1",
        ) == expected

    assert info_value(
        server,
        "mdp_current_database",
        user="admin",
        database="demo",
        schema="analytics",
        session_id="s-1",
    ) == "demo"
    assert info_value(
        server,
        "mdp_current_schema",
        user="admin",
        database="demo",
        schema="analytics",
        session_id="s-1",
    ) == "analytics"

    assert info_value(
        server,
        "mdp_refresh_metadata",
        user="admin",
        database="main",
        schema="public",
        session_id="s-1",
    ) == 7
    assert refreshed == [True]

    with pytest.raises(RewriteError):
        info_value(
            server,
            "mdp_refresh_metadata",
            user="reader",
            database="main",
            schema="public",
            session_id="s-1",
        )
