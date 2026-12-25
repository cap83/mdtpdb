# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Parsing of the SQL USE <database> command."""

from __future__ import annotations

import pytest

from mdtpdb.sql.admin import parse_use_database
from mdtpdb.sql.rewrite import RewriteError


def test_use_database_forms():
    assert parse_use_database("USE analytics") == "analytics"
    assert parse_use_database("use analytics;") == "analytics"
    assert parse_use_database('USE "my db"') == "my db"
    assert parse_use_database('USE "a""b"') == 'a"b'
    assert parse_use_database("USE DATABASE analytics") == "analytics"
    assert parse_use_database("-- switch\nUSE analytics") == "analytics"
    assert parse_use_database("SELECT 1") is None


@pytest.mark.parametrize(
    "sql",
    [
        "USE",
        "USE analytics.public",
        "USE SCHEMA public",
    ],
)
def test_invalid_use_is_rejected(sql):
    with pytest.raises(RewriteError) as exc:
        parse_use_database(sql)
    assert exc.value.code == "42601"
