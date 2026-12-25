# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small checks for the MDTPDB SQLAlchemy dialect module."""

from __future__ import annotations

from sqlalchemy import types as sqltypes

from mdtpdb_sqlalchemy.dialect import (
    MDTPDBDialect,
    MDTPDBUserDefinedType,
    _with_wait,
)


def test_dml_wait_is_appended():
    statement = "INSERT INTO public.items (id) VALUES ($1)"

    assert _with_wait(statement) == statement + " WAIT 30"


def test_existing_wait_is_preserved():
    statement = "DELETE FROM public.items WHERE id = $1 WAIT 5;"

    assert _with_wait(statement) == statement


def test_dialect_disables_postgresql_only_features():
    dialect = MDTPDBDialect()

    assert dialect.name == "mdtpdb"
    assert dialect.driver == "psycopg"
    assert dialect.insert_returning is False
    assert dialect.update_returning is False
    assert dialect.delete_returning is False
    assert dialect.supports_sane_rowcount is False


def test_custom_mdp_types_are_reflected_as_user_defined_types():
    dialect = MDTPDBDialect()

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


def test_custom_arrays_reflect_element_type():
    dialect = MDTPDBDialect()

    type_ = dialect._column_type("ARRAY", "_uint4", "mdp")
    assert isinstance(type_, sqltypes.ARRAY)
    assert isinstance(type_.item_type, MDTPDBUserDefinedType)
    assert type_.item_type.get_col_spec() == "mdp.uint4"


def test_builtin_arrays_keep_native_types():
    dialect = MDTPDBDialect()

    type_ = dialect._column_type("ARRAY", "_int4", "pg_catalog")
    assert isinstance(type_, sqltypes.ARRAY)
    assert isinstance(type_.item_type, sqltypes.INTEGER)
