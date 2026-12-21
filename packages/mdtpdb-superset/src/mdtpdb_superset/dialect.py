# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""SQLAlchemy 1.4 dialect used by Apache Superset 6.1 with MDTPDB.

Superset 6.1 pins SQLAlchemy 1.4. The stock PostgreSQL dialect enables its
PostgreSQL 10+ reflection SQL based on ``SELECT version()``. That SQL calls
``pg_get_serial_sequence``, ``json_build_object``, ``generate_subscripts`` and
uses the ``regclass`` type, none of which MDTPDB implements.

MDTPDB's PostgreSQL-compatible catalog exposes columns, tables, schemas and
views. This dialect uses the PostgreSQL 9.6 reflection path and reports empty
constraint/index metadata, matching the MDTPDB catalog's capabilities. The
dialect identifies itself as ``mdtpdb`` rather than pretending to be
PostgreSQL; Superset pairs it with the MDTPDB engine spec.
"""

from __future__ import annotations

from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2


class MDTPDBSupersetDialect(PGDialect_psycopg2):
    """PostgreSQL-wire dialect with MDTPDB-compatible reflection.

    The dialect is registered under the ``mdtpdb`` backend and the
    ``psycopg2`` driver, so the SQLAlchemy URI is ``mdtpdb+psycopg2://...``
    and Superset selects its MDTPDB engine spec.
    """

    name = "mdtpdb"
    driver = "psycopg2"
    supports_statement_cache = True

    def _get_server_version_info(self, connection):
        # The 9.6 reflection path avoids identity, sequence and
        # generate_subscripts queries. MDTPDB does not implement those
        # PostgreSQL features, so advertising a modern catalog version would
        # only make SQLAlchemy issue queries the server cannot answer.
        return (9, 6)

    # MDTPDB does not enforce constraints or indexes. Return the same shape as
    # SQLAlchemy's PostgreSQL inspector instead of issuing catalog queries that
    # depend on generate_subscripts or pg_get_serial_sequence.
    def get_pk_constraint(self, connection, table_name, schema=None, **kw):
        return {"constrained_columns": [], "name": None}

    def get_foreign_keys(self, connection, table_name, schema=None, **kw):
        return []

    def get_indexes(self, connection, table_name, schema=None, **kw):
        return []

    def get_unique_constraints(self, connection, table_name, schema=None, **kw):
        return []

    def get_check_constraints(self, connection, table_name, schema=None, **kw):
        return []

    def get_table_comment(self, connection, table_name, schema=None, **kw):
        return {"text": None}

    def get_table_options(self, connection, table_name, schema=None, **kw):
        return {}
