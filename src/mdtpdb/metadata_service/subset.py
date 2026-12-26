# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Build the small metadata slice needed for one SQL statement.

The full catalog can contain thousands of tables. A session only needs the
tables/views referenced by its statement and the grants of its user (plus the
user's roles). This module builds that slice; it deliberately reuses the source
entity objects but does not mutate them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from mdtpdb.catalog.enum_types import EnumTypeRef
from mdtpdb.catalog.metadata.model import (
    DefaultPrivilegeMetadata,
    GrantMetadata,
    Metadata,
    RoleMetadata,
    RoleUserMetadata,
    TableMetadata,
    UserMetadata,
    ViewMetadata,
)
from mdtpdb.metadata_service.query_index import (
    QueryMetadataIndex,
    build_query_metadata_index,
)
from mdtpdb.sql.dialect import MdtpDuckDB


@dataclass
class QueryDatabase:
    """Database subset understood by the SQL rewriter."""

    name: str
    location: str = ""
    oid: int = 0
    schemas: dict[str, "QuerySchema"] = field(default_factory=dict)


@dataclass
class QuerySchema:
    """Schema subset understood by the SQL rewriter."""

    name: str
    oid: int = 0
    tables: dict[str, TableMetadata] = field(default_factory=dict)
    views: dict[str, ViewMetadata] = field(default_factory=dict)
    functions: dict = field(default_factory=dict)


@dataclass
class QueryMetadata:
    """A lightweight metadata object for one session query."""

    databases: dict[str, QueryDatabase] = field(default_factory=dict)
    users: list[UserMetadata] = field(default_factory=list)
    roles: list[RoleMetadata] = field(default_factory=list)
    role_users: list[RoleUserMetadata] = field(default_factory=list)
    grants: list[GrantMetadata] = field(default_factory=list)
    default_privileges: list[DefaultPrivilegeMetadata] = field(default_factory=list)
    enum_types: list[EnumTypeRef] = field(default_factory=list)


def _table_parts(table: exp.Table) -> list[str] | None:
    if not isinstance(table.this, exp.Identifier):
        return None
    parts = [
        part.name
        for part in (
            table.args.get("catalog"),
            table.args.get("db"),
            table.this,
        )
        if part is not None
    ]
    return parts or None


def _resolve_table_name(
    table: exp.Table,
    database: str | None,
    schema: str | None,
) -> tuple[str, str, str] | None:
    parts = _table_parts(table)
    if not parts:
        return None

    if len(parts) == 1:
        if not database:
            return None
        return database, schema or "public", parts[0]
    if len(parts) == 2:
        if not database:
            return None
        return database, parts[0], parts[1]
    return parts[0], parts[1], parts[2]


_EXPLAIN = re.compile(
    r"^\s*EXPLAIN(?:\s+ANALYZE)?(?:\s*\([^)]*\))?\s+(?P<query>.+)$",
    re.IGNORECASE | re.DOTALL,
)


def _reference_tables(
    sql: str,
    database: str | None,
    schema: str | None,
) -> list[tuple[str, str, str]]:
    # sqlglot represents EXPLAIN as an opaque Command, so the inner statement
    # must be parsed for table/view discovery. Otherwise an EXPLAIN over a
    # view produces an empty metadata slice and a false 3D000.
    explain = _EXPLAIN.match(sql.strip())
    if explain is not None:
        sql = explain.group("query")
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except (SqlglotError, Exception):
        return []

    refs: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(table: exp.Table, cte_names: set[str]) -> None:
        if table.name and table.name.lower() in cte_names:
            return
        resolved = _resolve_table_name(table, database, schema)
        if resolved is None:
            return
        key = tuple(part.lower() for part in resolved)
        if key not in seen:
            seen.add(key)
            refs.append(resolved)

    try:
        scopes = traverse_scope(expression)
    except Exception:
        scopes = []

    for scope in scopes:
        cte_names = {
            str(name).lower()
            for name in getattr(scope, "cte_sources", {})
        }
        for table in scope.tables:
            add(table, cte_names)

    # DESCRIBE/SHOW and unusual AST shapes may not expose tables through scope
    # sources. The fallback is harmless for normal SELECTs because duplicates
    # are removed above.
    all_ctes = {
        str(name).lower()
        for scope in scopes
        for name in getattr(scope, "cte_sources", {})
    }
    for table in expression.find_all(exp.Table):
        add(table, all_ctes)

    return refs


def _rights(
    metadata: Metadata,
    user: str | None,
    index: QueryMetadataIndex | None = None,
) -> tuple[
    list[UserMetadata],
    list[RoleMetadata],
    list[RoleUserMetadata],
    list[GrantMetadata],
    list[DefaultPrivilegeMetadata],
]:
    """Only the user and grants that can affect this user's permissions."""
    if not user:
        return [], [], [], [], []
    if index is None:
        index = build_query_metadata_index(metadata)

    user_obj = index.users_by_name.get(user.lower())
    if user_obj is None:
        return [], [], [], [], []

    role_users = list(index.role_users_by_user_id.get(user_obj.id, ()))
    roles: list[RoleMetadata] = []
    seen_roles: set[int] = set()
    for member in role_users:
        role = index.roles_by_id.get(member.role_id)
        if role is not None and role.id not in seen_roles:
            seen_roles.add(role.id)
            roles.append(role)

    subjects = {user_obj.oid} | {role.oid for role in roles}
    grants: list[GrantMetadata] = []
    defaults: list[DefaultPrivilegeMetadata] = []
    for subject in subjects:
        grants.extend(index.grants_by_subject_oid.get(subject, ()))
        defaults.extend(
            index.default_privileges_by_subject_oid.get(subject, ())
        )
    return [user_obj], roles, role_users, grants, defaults


def build_query_metadata(
    metadata: Metadata,
    sql: str,
    *,
    database: str | None,
    schema: str | None,
    user: str | None,
    index: QueryMetadataIndex | None = None,
) -> QueryMetadata:
    """Return only the tables/views and rights needed by ``sql``."""
    if index is None:
        index = build_query_metadata_index(metadata)
    result = QueryMetadata()
    (
        result.users,
        result.roles,
        result.role_users,
        result.grants,
        result.default_privileges,
    ) = _rights(metadata, user, index)

    visited: set[tuple[str, str, str]] = set()

    def add_object(
        db_name: str,
        schema_name: str,
        object_name: str,
    ) -> None:
        key = (db_name.lower(), schema_name.lower(), object_name.lower())
        if key in visited:
            return
        visited.add(key)

        database_obj = index.lookup(
            getattr(metadata, "databases", {}) or {},
            db_name,
        )
        if database_obj is None:
            return
        schema_obj = index.lookup(database_obj.schemas, schema_name)
        if schema_obj is None:
            return

        # Keep the database/schema context even when the object itself was
        # dropped: the rewriter must report 42P01, not 3D000/3F000.
        qdb = result.databases.get(database_obj.name)
        if qdb is None:
            qdb = QueryDatabase(
                name=database_obj.name,
                location=database_obj.location,
                oid=database_obj.oid,
            )
            result.databases[database_obj.name] = qdb
        qschema = qdb.schemas.get(schema_obj.name)
        if qschema is None:
            qschema = QuerySchema(
                name=schema_obj.name,
                oid=schema_obj.oid,
            )
            qdb.schemas[schema_obj.name] = qschema

        table_obj = index.lookup(schema_obj.tables, object_name)
        view_obj = index.lookup(schema_obj.views, object_name)
        if table_obj is None and view_obj is None:
            return

        if table_obj is not None:
            qschema.tables[table_obj.name] = table_obj
            return

        qschema.views[view_obj.name] = view_obj
        # A view needs the tables it reads: resolve them in the view's schema.
        for db, sch, name in _reference_tables(
            view_obj.sql,
            database_obj.name,
            schema_obj.name,
        ):
            add_object(db, sch, name)

    for db_name, schema_name, table_name in _reference_tables(
        sql,
        database,
        schema or "public",
    ):
        add_object(db_name, schema_name, table_name)

    enum_databases = {
        database.lower() for database in (result.databases or {}) if database
    }
    if database:
        enum_databases.add(database.lower())
    if enum_databases:
        result.enum_types = index.enum_refs_for_databases(enum_databases)
    else:
        # No database context was provided; keep the full enum slice to avoid
        # dropping a type needed by a statement in an unknown database.
        result.enum_types = list(index.enum_refs)

    return result
