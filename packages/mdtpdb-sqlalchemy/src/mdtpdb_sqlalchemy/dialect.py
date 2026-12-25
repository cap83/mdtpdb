# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""SQLAlchemy dialect for MDTPDB's PostgreSQL wire frontend.

MDTPDB speaks enough PostgreSQL for psycopg and SQLAlchemy to connect, but its
catalog is not a PostgreSQL catalog.  Reflection is therefore served from
MDTPDB's information_schema tables instead of SQLAlchemy's PostgreSQL catalog
queries, which depend on functions (``to_regtype``, ``generate_subscripts``) and
escape clauses that MDTPDB does not implement.
"""

from __future__ import annotations

import re

from sqlalchemy import types as sqltypes
from sqlalchemy.dialects.postgresql.base import PGDDLCompiler
from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg
from sqlalchemy.engine.reflection import ReflectionDefaults
from sqlalchemy.sql import text

_WAIT_SUFFIX = re.compile(r"\bwait(?:\s+\d+)?\s*;?\s*$", re.IGNORECASE)
_DML_PREFIX = re.compile(
    r"^\s*(?:insert|update|delete|merge)\b", re.IGNORECASE
)
_ARRAY_ELEMENT_NAMES = {
    "bool": "boolean",
    "char": "char",
    "bpchar": "char",
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
    "timestamptz": "timestamp",
    "timetz": "time",
}


def _with_wait(statement: str) -> str:
    """MDTPDB permanent DML is queued unless it carries WAIT."""
    if _WAIT_SUFFIX.search(statement):
        return statement
    return statement.rstrip().rstrip(";") + " WAIT 30"


class MDTPDBUserDefinedType(sqltypes.UserDefinedType):
    """Reflect ``mdp`` scalar/array types without degrading to NullType."""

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


class MDTPDBDDLCompiler(PGDDLCompiler):
    """Emit plain integer columns instead of PostgreSQL SERIAL types."""

    def get_column_specification(self, column, **kwargs):
        text = super().get_column_specification(column, **kwargs)
        return (
            text.replace(" BIGSERIAL", " BIGINT")
            .replace(" SMALLSERIAL", " SMALLINT")
            .replace(" SERIAL", " INTEGER")
        )


class MDTPDBDialect(PGDialect_psycopg):
    """SQLAlchemy dialect for ``mdtpdb+psycopg://`` URLs."""

    name = "mdtpdb"
    driver = "psycopg"
    default_schema_name = "public"
    supports_statement_cache = True
    ddl_compiler = MDTPDBDDLCompiler

    # MDTPDB has no PostgreSQL RETURNING, sequences, or identity columns.
    insert_returning = False
    update_returning = False
    delete_returning = False
    insert_executemany_returning = False
    update_executemany_returning = False
    delete_executemany_returning = False
    supports_sane_rowcount = False
    supports_sane_multi_rowcount = False

    def __init__(self, **kwargs):
        # MDTPDB does not install hstore. SQLAlchemy otherwise probes it with
        # psycopg's TypeInfo.fetch(), whose to_regtype() call MDTPDB rejects.
        kwargs["use_native_hstore"] = False
        super().__init__(**kwargs)

    def initialize(self, connection):
        super().initialize(connection)
        # PGDialect.initialize() enables these from the reported server
        # version; MDTPDB does not implement either feature.
        self.supports_identity_columns = False
        self.supports_sequences = False

    def _should_wait(self, context) -> bool:
        return bool(
            context is not None
            and (
                getattr(context, "isinsert", False)
                or getattr(context, "isupdate", False)
                or getattr(context, "isdelete", False)
            )
        )

    def do_execute(self, cursor, statement, parameters, context=None):
        if self._should_wait(context) and _DML_PREFIX.match(statement):
            statement = _with_wait(statement)
        return super().do_execute(cursor, statement, parameters, context)

    def do_executemany(self, cursor, statement, parameters, context=None):
        if self._should_wait(context) and _DML_PREFIX.match(statement):
            statement = _with_wait(statement)
        return super().do_executemany(cursor, statement, parameters, context)

    # -- schemas and relations ------------------------------------------------

    def get_schema_names(self, connection, **kw):
        # SQLAlchemy's PostgreSQL query uses "ESCAPE '/'"; DuckDB accepts only
        # the default backslash escape. A simple NOT LIKE is sufficient here.
        return list(
            connection.execute(
                text(
                    "SELECT nspname FROM pg_catalog.pg_namespace "
                    "WHERE nspname NOT LIKE 'pg_%' ORDER BY nspname"
                )
            ).scalars()
        )

    def get_table_names(self, connection, schema=None, **kw):
        schema_name = schema or self.default_schema_name
        rows = connection.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = :schema "
                "AND table_type IN ('BASE TABLE', 'FOREIGN TABLE') "
                "ORDER BY table_name"
            ),
            {"schema": schema_name},
        ).scalars()
        return list(rows)

    def get_view_names(self, connection, schema=None, **kw):
        schema_name = schema or self.default_schema_name
        rows = connection.execute(
            text(
                "SELECT table_name FROM information_schema.views "
                "WHERE table_schema = :schema ORDER BY table_name"
            ),
            {"schema": schema_name},
        ).scalars()
        return list(rows)

    # -- columns --------------------------------------------------------------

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
            if element_name == "char":
                element_type = sqltypes.CHAR()
            elif original_name == "timestamptz":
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

    def get_multi_columns(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        schema_name = schema or self.default_schema_name
        rows = connection.execute(
            text(
                "SELECT table_name, column_name, data_type, udt_name, "
                "udt_schema, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = :schema "
                "ORDER BY table_name, ordinal_position"
            ),
            {"schema": schema_name},
        ).mappings()
        wanted = set(filter_names) if filter_names is not None else None
        result: dict[tuple, list[dict]] = {}
        for row in rows:
            table_name = row["table_name"]
            if wanted is not None and table_name not in wanted:
                continue
            key = (schema, table_name)
            result.setdefault(key, []).append(
                {
                    "name": row["column_name"],
                    "type": self._column_type(
                        row["data_type"],
                        row["udt_name"],
                        row.get("udt_schema"),
                    ),
                    "nullable": row["is_nullable"] == "YES",
                    "default": row["column_default"],
                    "autoincrement": False,
                    "comment": None,
                }
            )
        return result

    def get_columns(self, connection, table_name, schema=None, **kw):
        values = self.get_multi_columns(
            connection, schema, [table_name], None, None, **kw
        )
        return values.get((schema, table_name), [])

    # -- metadata MDTPDB does not model --------------------------------------

    def _reflection_names(self, connection, schema, filter_names):
        if filter_names is not None:
            return list(filter_names)
        names = list(self.get_table_names(connection, schema=schema))
        names.extend(self.get_view_names(connection, schema=schema))
        return names

    def _empty_multi(self, connection, schema, filter_names, default):
        return {
            (schema, name): default()
            for name in self._reflection_names(connection, schema, filter_names)
        }

    def get_multi_pk_constraint(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(
            connection, schema, filter_names, ReflectionDefaults.pk_constraint
        )

    def get_pk_constraint(self, connection, table_name, schema=None, **kw):
        return self.get_multi_pk_constraint(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), ReflectionDefaults.pk_constraint())

    def get_multi_foreign_keys(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(
            connection, schema, filter_names, ReflectionDefaults.foreign_keys
        )

    def get_foreign_keys(self, connection, table_name, schema=None, **kw):
        return self.get_multi_foreign_keys(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), ReflectionDefaults.foreign_keys())

    def get_multi_indexes(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(
            connection, schema, filter_names, ReflectionDefaults.indexes
        )

    def get_indexes(self, connection, table_name, schema=None, **kw):
        return self.get_multi_indexes(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), ReflectionDefaults.indexes())

    def get_multi_unique_constraints(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(
            connection,
            schema,
            filter_names,
            ReflectionDefaults.unique_constraints,
        )

    def get_unique_constraints(self, connection, table_name, schema=None, **kw):
        return self.get_multi_unique_constraints(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), ReflectionDefaults.unique_constraints())

    def get_multi_check_constraints(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(
            connection,
            schema,
            filter_names,
            ReflectionDefaults.check_constraints,
        )

    def get_check_constraints(self, connection, table_name, schema=None, **kw):
        return self.get_multi_check_constraints(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), ReflectionDefaults.check_constraints())

    def get_multi_table_comment(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(
            connection,
            schema,
            filter_names,
            ReflectionDefaults.table_comment,
        )

    def get_table_comment(self, connection, table_name, schema=None, **kw):
        return self.get_multi_table_comment(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), ReflectionDefaults.table_comment())

    def get_multi_table_options(
        self, connection, schema, filter_names, scope, kind, **kw
    ):
        return self._empty_multi(connection, schema, filter_names, dict)

    def get_table_options(self, connection, table_name, schema=None, **kw):
        return self.get_multi_table_options(
            connection, schema, [table_name], None, None, **kw
        ).get((schema, table_name), {})
