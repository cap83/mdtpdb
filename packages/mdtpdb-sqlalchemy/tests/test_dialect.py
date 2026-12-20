# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Small checks for the MDTPDB SQLAlchemy dialect module."""

from __future__ import annotations

from mdtpdb_sqlalchemy.dialect import MDTPDBDialect, _with_wait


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
