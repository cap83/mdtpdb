# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

import pytest

from mdtpdb.runtime.duckdb_extensions import (
    configure_duckdb_extensions,
    normalize_extension_names,
)


class _FakeConnection:
    def __init__(self):
        self.statements = []

    def execute(self, sql):
        self.statements.append(sql)


def test_normalize_extension_names():
    assert normalize_extension_names(["Excel", " FTS ", "excel"]) == [
        "excel",
        "fts",
    ]
    assert normalize_extension_names(None) == []


def test_normalize_extension_names_rejects_unsafe_name():
    with pytest.raises(ValueError):
        normalize_extension_names(["excel;DROP TABLE x"])


def test_configure_extensions_installs_and_loads(tmp_path):
    connection = _FakeConnection()
    directory = tmp_path / "extensions"
    config = SimpleNamespace(
        enabled=["excel", "fts"],
        install=True,
        directory=str(directory),
    )

    result = configure_duckdb_extensions(
        connection,
        config,
        install=True,
        load=True,
    )

    assert result == ["excel", "fts"]
    assert directory.is_dir()
    assert connection.statements[0] == (
        f"SET extension_directory = '{directory.resolve()}'"
    )
    assert "INSTALL excel" in connection.statements
    assert "INSTALL fts" in connection.statements
    assert "LOAD excel" in connection.statements
    assert "LOAD fts" in connection.statements


def test_session_load_never_installs(tmp_path):
    connection = _FakeConnection()
    directory = tmp_path / "extensions"
    directory.mkdir()
    config = SimpleNamespace(
        enabled=["excel"],
        install=True,
        directory=str(directory),
    )

    configure_duckdb_extensions(connection, config, load=True)

    assert connection.statements == [
        f"SET extension_directory = '{directory.resolve()}'",
        "LOAD excel",
    ]


def test_missing_extension_directory_fails_for_session(tmp_path):
    config = SimpleNamespace(
        enabled=["excel"],
        install=False,
        directory=str(tmp_path / "missing"),
    )

    with pytest.raises(RuntimeError, match="extension directory does not exist"):
        configure_duckdb_extensions(
            _FakeConnection(),
            config,
            install=False,
            load=True,
        )
