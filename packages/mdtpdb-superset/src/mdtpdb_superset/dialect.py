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

from sqlalchemy import types as sqltypes
from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
from sqlalchemy.sql import text

_ARRAY_ELEMENT_NAMES = {
    "bool": "boolean",
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
    "timestamptz": "timestamp",
    "timetz": "time",
}


class MDTPDBUserDefinedType(sqltypes.UserDefinedType):
    """Reflect an ``mdp`` scalar/array type instead of NullType."""

    cache_ok = True

    def __init__(self, name: str, schema: str = "mdp"):
        self.name = name
        self.schema = schema

    def get_col_spec(self, **kw) -> str:
        if self.schema:
            return f"{self.schema}.{self.name}"
        return self.name

    def __repr__(self) -> str:
        return f"MDTPDBUserDefinedType({self.schema + '.' if self.schema else ''}{self.name})"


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

    def _column_type(
        self,
        data_type: str | None,
        udt_name: str | None = None,
        udt_schema: str | None = None,
    ):
        name = (data_type or "").lower()
        custom_schema = (
            udt_schema
            if udt_schema and udt_schema.lower() != "pg_catalog"
            else None
        )
        if name == "array":
            element_name = (udt_name or "").lower()
            if element_name.startswith("_"):
                element_name = element_name[1:]
            original_name = element_name
            element_name = _ARRAY_ELEMENT_NAMES.get(
                element_name, element_name
            )
            if original_name == "timestamptz":
                element_type = sqltypes.TIMESTAMP(timezone=True)
            elif original_name == "timetz":
                element_type = sqltypes.TIME(timezone=True)
            else:
                element_cls = self.ischema_names.get(element_name)
                if element_cls is not None:
                    element_type = element_cls()
                elif custom_schema and original_name:
                    element_type = MDTPDBUserDefinedType(
                        original_name, custom_schema
                    )
                else:
                    element_type = sqltypes.NullType()
            return sqltypes.ARRAY(element_type)
        type_cls = self.ischema_names.get(name)
        if type_cls is not None:
            return type_cls()
        if custom_schema and udt_name:
            return MDTPDBUserDefinedType(udt_name, custom_schema)
        return sqltypes.NullType()

    def get_columns(self, connection, table_name, schema=None, **kw):
        """Read MDTPDB's information_schema instead of PostgreSQL format_type.

        ``format_type`` renders custom ``mdp`` types as bare names, which
        SQLAlchemy's stock PostgreSQL dialect cannot map. information_schema
        carries ``udt_schema``/``udt_name`` and is enough for both built-in and
        user-defined types.
        """

        schema_name = schema or self.default_schema_name
        rows = connection.execute(
            text(
                "SELECT column_name, data_type, udt_name, udt_schema, "
                "is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = :table "
                "ORDER BY ordinal_position"
            ),
            {"schema": schema_name, "table": table_name},
        ).fetchall()
        columns = []
        for (
            name,
            data_type,
            udt_name,
            udt_schema,
            nullable,
            default,
        ) in rows:
            columns.append(
                {
                    "name": name,
                    "type": self._column_type(
                        data_type, udt_name, udt_schema
                    ),
                    "nullable": nullable == "YES",
                    "default": default,
                    "autoincrement": False,
                    "comment": None,
                }
            )
        return columns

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
