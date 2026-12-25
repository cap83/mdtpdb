# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small checks for the Superset SQLAlchemy 1.4 compatibility dialect."""

from __future__ import annotations

from importlib.metadata import entry_points

from sqlalchemy import types as sqltypes

from mdtpdb_superset.dialect import (
    MDTPDBSupersetDialect,
    MDTPDBUserDefinedType,
)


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


def test_custom_mdp_types_reflect_from_information_schema():
    dialect = MDTPDBSupersetDialect()
    for name in (
        "uint16",
        "time_ns",
        "timestamp_ns",
        "bignum",
        "union",
        "geometry",
        "variant",
    ):
        type_ = dialect._column_type("USER-DEFINED", name, "mdp")
        assert isinstance(type_, MDTPDBUserDefinedType)
        assert type_.get_col_spec() == f"mdp.{name}"


def test_custom_array_and_text_array_mapping():
    dialect = MDTPDBSupersetDialect()

    custom = dialect._column_type("ARRAY", "_uint4", "mdp")
    assert isinstance(custom, sqltypes.ARRAY)
    assert isinstance(custom.item_type, MDTPDBUserDefinedType)
    assert custom.item_type.get_col_spec() == "mdp.uint4"

    text_array = dialect._column_type("ARRAY", "_text", "pg_catalog")
    assert isinstance(text_array, sqltypes.ARRAY)
    assert isinstance(text_array.item_type, sqltypes.TEXT)


def test_get_columns_uses_information_schema():
    dialect = MDTPDBSupersetDialect()

    class Result:
        def fetchall(self):
            return [
                ("u", "USER-DEFINED", "uint16", "mdp", "YES", None),
                ("arr", "ARRAY", "_text", "pg_catalog", "NO", None),
            ]

    class Connection:
        def execute(self, statement, parameters):
            assert "information_schema.columns" in str(statement)
            assert parameters == {"schema": "public", "table": "demo"}
            return Result()

    columns = dialect.get_columns(Connection(), "demo", schema="public")
    assert columns[0]["name"] == "u"
    assert isinstance(columns[0]["type"], MDTPDBUserDefinedType)
    assert columns[1]["nullable"] is False
    assert isinstance(columns[1]["type"].item_type, sqltypes.TEXT)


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
