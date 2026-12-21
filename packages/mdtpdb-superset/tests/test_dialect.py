# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small checks for the Superset SQLAlchemy 1.4 compatibility dialect."""

from __future__ import annotations

from importlib.metadata import entry_points

from mdtpdb_superset.dialect import MDTPDBSupersetDialect


def _entry_points(group: str):
    points = entry_points()
    if hasattr(points, "select"):
        return list(points.select(group=group))
    return list(points.get(group, []))


def test_dialect_registration_shape():
    dialect = MDTPDBSupersetDialect()

    assert dialect.name == "mdtpdb"
    assert dialect.driver == "psycopg2"
    assert dialect.supports_statement_cache is True


def test_superset_engine_spec_entry_point_is_registered():
    assert any(
        point.name == "mdtpdb"
        and point.value == "mdtpdb_superset.engine_spec:MdtpdbEngineSpec"
        for point in _entry_points("superset.db_engine_specs")
    )


def test_reflection_uses_postgresql_96_path():
    dialect = MDTPDBSupersetDialect()

    assert dialect._get_server_version_info(None) == (9, 6)


def test_reflection_reports_no_constraints_or_indexes():
    dialect = MDTPDBSupersetDialect()

    assert dialect.get_pk_constraint(None, "orders") == {
        "constrained_columns": [],
        "name": None,
    }
    assert dialect.get_foreign_keys(None, "orders") == []
    assert dialect.get_indexes(None, "orders") == []
    assert dialect.get_unique_constraints(None, "orders") == []
    assert dialect.get_check_constraints(None, "orders") == []
    assert dialect.get_table_comment(None, "orders") == {"text": None}
    assert dialect.get_table_options(None, "orders") == {}
