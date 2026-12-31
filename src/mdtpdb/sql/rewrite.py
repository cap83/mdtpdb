# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
SQL rewriting against the catalog and permission checks.

The user writes regular DuckDB-style SQL:

    SELECT * FROM orders;
    SELECT * FROM sales.public.orders;
    CREATE TEMP TABLE t AS SELECT * FROM orders;

Before execution in the session process the query is parsed and every table
present in the catalog is replaced with a parquet read from its location:

    SELECT * FROM read_parquet('C:/data/orders');

Session temporary tables are not rewritten: they are regular DuckDB tables
that live only inside the session process.

Privileges (`catalog_grant`) are checked along the way, and the set of
statements is restricted: a session is read-only analytics plus temporary
tables, not an arbitrary DuckDB with file access.
"""

from dataclasses import dataclass
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from mdtpdb.catalog.metadata.model import (
    DEFAULT_SCHEMA,
    GrantMetadata,
    Metadata,
    MetadataObject,
    RoleMetadata,
    RoleUserMetadata,
    TableMetadata,
    UserMetadata,
)
from mdtpdb.catalog.enum_types import enum_labels_from_type
from mdtpdb.catalog.partitioning import partition_may_match
from mdtpdb.sql.text import lookup_name
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.runtime.trace import trace_stage
from mdtpdb.sql.pg_array_types import rewrite_postgres_array_type_aliases
from mdtpdb.sql.pg_uint_types import rewrite_pg_uint_type_aliases
from mdtpdb.storage.type_codecs import (
    is_text_storage,
    read_cast_expression,
)
from mdtpdb.storage.files.s3 import is_s3_uri, s3_glob

# Function names that read/write files, execute dynamic SQL, or otherwise
# bypass the catalog. Checked both as table sources and as nested calls.
FORBIDDEN_FUNCTIONS = frozenset(
    {
        # File readers
        "read_parquet",
        "parquet_scan",
        "read_csv",
        "read_csv_auto",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_text",
        "read_blob",
        "read_json_objects",
        "read_json_objects_auto",
        "read_ndjson_auto",
        "read_ndjson_objects",
        "read_duckdb",
        "read_single_csv_file",
        "read_single_json_file",
        "read_single_parquet_file",
        "sniff_csv",
        "glob",
        # Parquet metadata and keys
        "parquet_metadata",
        "parquet_schema",
        "parquet_file_metadata",
        "parquet_kv_metadata",
        "parquet_bloom_probe",
        "parquet_full_metadata",
        "parquet_page_index",
        "add_parquet_key",
        # Database copies and imports
        "copy_database",
        "import_database",
        # External memory pointers
        "arrow_scan",
        "arrow_scan_dumb",
        "pandas_scan",
        "python_arrow_scan",
        # Profiling/logging writes
        "enable_profiling",
        "enable_logging",
        # Dynamic SQL
        "query",
        "query_table",
        "json_execute_serialized_sql",
        "json_deserialize_sql",
        "json_serialize_sql",
        # Extensions that may autoload and read external sources
        "sqlite_scan",
        "sqlite_attach",
        "postgres_scan",
        "postgres_attach",
        "postgres_query",
        "mysql_scan",
        "mysql_attach",
        "mysql_query",
        "delta_scan",
        "iceberg_scan",
        "iceberg_metadata",
        "read_xlsx",
        "st_read",
        "add_grammar_extension",
        "remove_grammar_extension",
        "create_external_resource",
        "register_external_resource",
        "register_external_resource_type",
        "deregister_external_resource",
        "destroy_external_resource",
        "duckdb_external_resources",
        "duckdb_external_resource_types",
        "duckdb_extension_repositories",
    }
)

_SELECT_TYPES = tuple(
    kind for kind in (getattr(exp, "Select", None), getattr(exp, "Union", None)) if kind
)
_OTHER_ALLOWED = tuple(
    kind
    for kind in (
        getattr(exp, "Show", None),
        getattr(exp, "Describe", None),
        getattr(exp, "Explain", None),
        getattr(exp, "Set", None),
        getattr(exp, "Pragma", None),
    )
    if kind
)

_EXTENSION_SETTINGS = frozenset(
    {
        "allow_community_extensions",
        "allow_extensions_metadata_mismatch",
        "allow_parser_override_extension",
        "allow_unsigned_extensions",
        "autoinstall_extension_repository",
        "autoinstall_known_extensions",
        "autoload_known_extensions",
        "custom_extension_repository",
        "extension_directories",
        "extension_directory",
    }
)


def _extension_setting_names(expression: exp.Expression) -> set[str]:
    """Return setting names assigned by SET/PRAGMA for the extension policy."""
    names: set[str] = set()
    if isinstance(expression, exp.Set):
        targets = []
        for item in expression.args.get("expressions") or []:
            assignment = getattr(item, "this", None)
            if isinstance(assignment, exp.EQ):
                targets.append(assignment.this)
    elif isinstance(expression, exp.Pragma):
        target = expression.this
        if isinstance(target, exp.EQ):
            target = target.this
        targets = [target]
    else:
        return names
    for target in targets:
        if isinstance(target, exp.Column) and target.name:
            names.add(target.name.lower())
    return names


def _check_extension_settings(expression: exp.Expression) -> None:
    blocked = _extension_setting_names(expression) & _EXTENSION_SETTINGS
    if blocked:
        raise RewriteError(
            "DuckDB extension settings are administrator-controlled: "
            + ", ".join(sorted(blocked)),
            "0A000",
        )
_TARGET_TYPES = tuple(
    kind
    for kind in (
        getattr(exp, "Create", None),
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
    )
    if kind
)


class RewriteError(Exception):
    """The query cannot be rewritten/executed; `code` is the client SQLSTATE."""

    def __init__(self, message: str, code: str = "42000") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class SessionContext:
    user: str | None = None
    database: str | None = None
    schema: str = DEFAULT_SCHEMA


def _entities(metadata: Metadata, attribute: str, entity_cls) -> list:
    """
    Entities from the snapshot.

    In the parent process the snapshot is backed by the flat catalog, while
    the session process only has the snapshot itself: take the list from it.
    """
    items = getattr(metadata, attribute, None)
    if items:
        return list(items)

    catalog = MetadataObject.catalog
    if catalog is None:
        return []

    return catalog.get_all(entity_cls)


class PermissionChecker:
    """
    Table read privileges based on `catalog_grant`.

    Anonymous/open mode (no users configured) remains open for bootstrap.
    A named user with no grants has no access; grants must be issued explicitly.
    """

    def __init__(self, metadata: Metadata, user: str | None) -> None:
        self.open = True
        self.superuser = False
        self.grants: list[GrantMetadata] = []
        self.user = None
        self.owner_oids: set[int] = set()

        if not user:
            return

        # Named users are deny-by-default. If the name is unknown, keep the
        # checker closed as well.
        self.open = False

        users = _entities(metadata, "users", UserMetadata)
        for candidate in users:
            if candidate.name.lower() == user.lower():
                self.user = candidate
                break

        if self.user is None:
            return

        self.owner_oids = {self.user.oid}

        if self.user.is_superuser:
            self.superuser = True
            return

        role_users = _entities(metadata, "role_users", RoleUserMetadata)
        roles = _entities(metadata, "roles", RoleMetadata)
        grants = _entities(metadata, "grants", GrantMetadata)

        role_ids = {
            member.role_id
            for member in role_users
            if member.user_id == self.user.id
        }
        role_oids = {role.oid for role in roles if role.id in role_ids}
        self.owner_oids |= role_oids
        subjects = {self.user.oid} | role_oids

        self.grants = [
            grant for grant in grants if grant.subject_oid in subjects
        ]

    def check(self, privileges, database, schema=None, table=None) -> None:
        """Check any privilege (SELECT/INSERT/CREATE/DELETE) on an object."""
        if self.open or self.superuser:
            return

        if isinstance(privileges, str):
            privileges = (privileges,)

        allowed = {str(privilege).upper() for privilege in privileges}
        allowed.add("ALL")

        objects = {database.oid}
        if schema is not None:
            objects.add(schema.oid)
        if table is not None:
            objects.add(getattr(table, "oid", -1))

        # PostgreSQL owners have all privileges on their objects. The owner
        # must be checked explicitly: a non-superuser who was granted CREATE
        # on a schema owns the table they create and can read it back.
        for obj in (database, schema, table):
            if obj is not None and getattr(obj, "owner_oid", 0) in self.owner_oids:
                return

        for grant in self.grants:
            if (
                grant.object_oid in objects
                and grant.privilege.upper() in allowed
            ):
                return

        if table is not None:
            target = f'"{schema.name}.{table.name}"'
        elif schema is not None:
            target = f'schema "{database.name}.{schema.name}"'
        else:
            target = f'database "{database.name}"'

        raise RewriteError(f"permission denied for {target}", "42501")

    def check_select(self, database, schema, table) -> None:
        self.check(("SELECT",), database, schema, table)


# These DuckDB logical types lose fidelity in a parquet roundtrip. Managed
# CTAS exports store them as VARCHAR; the catalog keeps the logical type and
# read_parquet is wrapped with a cast back to it.
STORAGE_TEXT_TYPES = {
    "TIME WITH TIME ZONE",
    "TIMETZ",
    "INTERVAL",
    "BIT",
    "UUID",
    "TIMESTAMP_NS",
}
_ARRAY_TYPE_RE = re.compile(r"\[(?:\d+)?\]$")


def _storage_text_type(data_type: str) -> str | None:
    name = (data_type or "").strip()
    return name if is_text_storage(name) else None


def _read_cast_type(data_type: str) -> str | None:
    """Logical types whose physical Parquet column may have lost fidelity.

    Managed DDL/DML writes can store list elements as text (Arrow cannot carry
    every nested DuckDB type). Casting back to the catalog type on read keeps
    the logical list element type authoritative.
    """
    storage = _storage_text_type(data_type)
    if storage is not None:
        return storage
    name = (data_type or "").strip()
    if enum_labels_from_type(name) is not None:
        return name
    if _ARRAY_TYPE_RE.search(name.upper()):
        # Preserve the catalog spelling: type keywords are case-insensitive,
        # but STRUCT field names are not and must keep their original case.
        return name
    return None


def _read_cast_for_column(name: str, data_type: str) -> str | None:
    expression = read_cast_expression(name, data_type)
    if expression is not None:
        return expression
    cast_type = _read_cast_type(data_type)
    if cast_type is None:
        return None
    escaped = name.replace('"', '""')
    return f'CAST("{escaped}" AS {cast_type})'


class TableResolver:
    """Turns a catalog table name into `read_parquet(...)`."""

    def __init__(
        self,
        metadata: Metadata,
        context: SessionContext,
        permissions: PermissionChecker,
        temp_tables: set[str],
        implicit_alias: bool = False,
        partition_log: list | None = None,
    ) -> None:
        self.metadata = metadata
        self.context = context
        self.permissions = permissions
        self.temp_tables = temp_tables
        self.implicit_alias = implicit_alias
        self.partition_log = partition_log

    def resolve(self, table: exp.Table):
        # PG clients (DBeaver) ask pg_get_keywords() for autocomplete; DuckDB
        # has no such table function, so answer with an empty compatible set.
        if isinstance(table.this, exp.Anonymous):
            if str(table.this.this).lower() == "pg_get_keywords":
                return self._empty_pg_keywords(table)

        # Already a table function (read_parquet etc.): leave it alone.
        if not isinstance(table.this, exp.Identifier):
            return self._reject_function(table)

        name = table.this.name
        parts = [
            part.name
            for part in (
                table.args.get("catalog"),
                table.args.get("db"),
                table.this,
            )
            if part is not None
        ]

        if len(parts) == 1 and name.lower() in self.temp_tables:
            return None

        if len(parts) == 1:
            database_name = self.context.database
            schema_name = self.context.schema
            table_name = name
        elif len(parts) == 2:
            database_name = self.context.database
            schema_name = parts[0]
            table_name = parts[1]
        elif len(parts) == 3:
            database_name, schema_name, table_name = parts
        else:
            raise RewriteError(f"invalid table reference: {table.sql()}", "42601")

        if not database_name:
            raise RewriteError("no database selected", "3D000")

        database = lookup_name(self.metadata.databases, database_name)
        if database is None:
            raise RewriteError(f'database "{database_name}" does not exist', "3D000")

        schema = lookup_name(database.schemas, schema_name)
        if schema is None:
            raise RewriteError(
                f'schema "{schema_name}" does not exist in database '
                f'"{database.name}"',
                "3F000",
            )

        table_meta = lookup_name(schema.tables, table_name)

        if table_meta is None:
            view_meta = lookup_name(schema.views, table_name)
            if view_meta is None:
                raise RewriteError(
                    f'relation "{schema.name}.{table_name}" does not exist',
                    "42P01",
                )

            return self._view_expression(
                view_meta, database, schema, table
            )

        self.permissions.check_select(database, schema, table_meta)

        location = table_meta.location
        if not location:
            location = (
                f"{database.location.rstrip('/\\')}/"
                f"{schema.name}/{table_meta.name}"
            )

        if table_meta.partition_strategy:
            selected = self._selected_partitions(table_meta, table)
            if self.partition_log is not None:
                self.partition_log.append(
                    {
                        "database": database.name,
                        "schema": schema.name,
                        "table": table_meta.name,
                        "partitions": [item.name for item in selected],
                        "files": [
                            f"{location.rstrip('/\\')}/"
                            f"{(item.directory or 'partitions/' + item.name).strip('/')}/"
                            f"{name}"
                            for item in selected
                            for name in item.files
                            if name
                        ],
                    }
                )
            base = location.rstrip("/\\")
            files = [
                f"{base}/{(partition.directory or 'partitions/' + partition.name).strip('/')}/{name}"
                for partition in selected
                for name in partition.files
                if name
            ]
            if not files:
                return self._empty_relation(table_meta, table)
            source = exp.Array(
                expressions=[exp.Literal.string(name) for name in files]
            )
        else:
            files = [name for name in (table_meta.files or []) if name]

            if files:
                # Managed table: read exactly the manifest files, which lets
                # compaction swap the file set atomically.
                base = location.rstrip("/\\")
                source = exp.Array(
                    expressions=[
                        exp.Literal.string(f"{base}/{name}") for name in files
                    ]
                )
            else:
                # External table: read the whole folder (a glob for S3 prefixes).
                source = exp.Literal.string(
                    s3_glob(location) if is_s3_uri(location) else location
                )

        function = exp.Anonymous(
            this="read_parquet",
            expressions=[source],
        )

        safe_columns = [
            (column.name, expression)
            for column in table_meta.columns
            if (
                expression := _read_cast_for_column(
                    column.name, column.data_type
                )
            )
            is not None
        ]
        alias = table.args.get("alias")
        if alias is None and self.implicit_alias:
            alias = exp.TableAlias(
                this=exp.to_identifier(table_meta.name)
            )
        if not safe_columns:
            return exp.Table(
                this=function, alias=alias.copy() if alias else None
            )

        # A managed CTAS export stores these columns as text in parquet so the
        # original value survives (TIMETZ offset, INTERVAL microseconds, BIT
        # text). Cast them back before the query sees the table.
        replacements = ", ".join(
            f'{expression} AS "{name.replace(chr(34), chr(34) * 2)}"'
            for name, expression in safe_columns
        )
        wrapped = sqlglot.parse_one(
            f"SELECT * REPLACE ({replacements}) FROM "
            f"{function.sql(dialect=MdtpDuckDB)}",
            read=MdtpDuckDB,
        )
        if alias is None:
            alias = exp.TableAlias(this=exp.to_identifier(table_meta.name))
        return exp.Subquery(this=wrapped, alias=alias.copy())

    def selected_partitions_for_dml(
        self,
        table_meta: TableMetadata,
        statement: exp.Expression,
    ):
        """Return partitions that can match an UPDATE/DELETE statement."""
        target = statement.this
        if isinstance(target, exp.Schema):
            target = target.this
        if not isinstance(target, exp.Table):
            return list(table_meta.partitions)
        return self._selected_partitions(table_meta, target, statement=statement)

    def _selected_partitions(
        self,
        table_meta: TableMetadata,
        table: exp.Table,
        *,
        statement: exp.Expression | None = None,
    ):
        partitions = [
            item
            for item in table_meta.partitions
            if getattr(item, "state", "active") == "active"
        ]
        if not partitions:
            return partitions
        select = statement if statement is not None else table.find_ancestor(exp.Select)
        if select is None:
            return partitions
        where = select.args.get("where")
        if where is None or where.this is None:
            return partitions
        key = table_meta.partition_column
        column = next(
            (
                item
                for item in table_meta.columns
                if item.name.lower() == (key or "").lower()
            ),
            None,
        )
        if column is None:
            return partitions
        alias = table.alias_or_name
        table_count = len(list(select.find_all(exp.Table)))
        result = []
        for partition in partitions:
            if self._condition_may_match(
                where.this,
                column.name,
                column.data_type,
                alias,
                table_meta.name,
                table_count,
                partition,
                table_meta.partition_strategy,
            ):
                result.append(partition)
        return result

    def _empty_relation(self, table_meta: TableMetadata, table: exp.Table):
        alias = table.args.get("alias")
        if alias is None:
            alias = exp.TableAlias(this=exp.to_identifier(table_meta.name))
        columns = ", ".join(
            f'CAST(NULL AS {column.data_type}) AS "{column.name.replace(chr(34), chr(34) * 2)}"'
            for column in table_meta.columns
        )
        expression = sqlglot.parse_one(
            f"SELECT {columns} WHERE FALSE", read=MdtpDuckDB
        )
        return exp.Subquery(this=expression, alias=alias.copy())

    def _condition_may_match(
        self,
        node: exp.Expression,
        key: str,
        data_type: str,
        alias: str,
        table_name: str,
        table_count: int,
        partition,
        strategy: str,
    ) -> bool:
        """Conservative predicate evaluation for one partition."""
        if isinstance(node, exp.Paren):
            return self._condition_may_match(
                node.this, key, data_type, alias, table_name,
                table_count, partition, strategy,
            )
        if isinstance(node, exp.And):
            return all(
                self._condition_may_match(
                    child, key, data_type, alias, table_name,
                    table_count, partition, strategy,
                )
                for child in (node.this, node.expression)
                if child is not None
            )
        if isinstance(node, exp.Or):
            return any(
                self._condition_may_match(
                    child, key, data_type, alias, table_name,
                    table_count, partition, strategy,
                )
                for child in (node.this, node.expression)
                if child is not None
            )

        def match_column(column) -> bool:
            if not isinstance(column, exp.Column):
                return False
            if column.name.lower() != key.lower():
                return False
            qualifier = column.table
            if qualifier:
                return qualifier.lower() in (alias.lower(), table_name.lower())
            return table_count == 1

        def literal(value):
            if isinstance(value, exp.Neg):
                inner = literal(value.this)
                return None if inner is None else -inner
            if isinstance(value, exp.Literal):
                raw = value.this
                if value.is_string:
                    return raw
                try:
                    if "." in raw:
                        return float(raw)
                    return int(raw)
                except ValueError:
                    return raw
            if isinstance(value, exp.Cast):
                return literal(value.this)
            return None

        op = None
        value = None
        if isinstance(node, exp.Between):
            low = literal(node.args.get("low"))
            high = literal(node.args.get("high"))
            if low is not None and high is not None and match_column(node.this):
                op, value = "between", (low, high)
        elif isinstance(node, exp.In):
            values = [literal(item) for item in (node.expressions or [])]
            if values and all(item is not None for item in values) and match_column(node.this):
                op, value = "in", tuple(values)
        else:
            comparison = {
                exp.EQ: "eq",
                exp.GT: "gt",
                exp.GTE: "gte",
                exp.LT: "lt",
                exp.LTE: "lte",
            }.get(type(node))
            if comparison is not None:
                left, right = node.this, node.expression
                if match_column(left) and literal(right) is not None:
                    op, value = comparison, literal(right)
                elif match_column(right) and literal(left) is not None:
                    reverse = {
                        "eq": "eq", "gt": "lt", "gte": "lte",
                        "lt": "gt", "lte": "gte",
                    }[comparison]
                    op, value = reverse, literal(left)

        if op is None:
            # Unsupported expression: fail open, never drop a partition.
            return True
        return partition_may_match(partition, strategy, data_type, op, value)

    def _view_expression(self, view, database, schema, table):
        """Catalog view -> subquery with rewritten tables."""
        self.permissions.check_select(database, schema, view)

        try:
            expression = sqlglot.parse_one(view.sql, read=MdtpDuckDB)
        except SqlglotError as exc:
            raise RewriteError(
                f'view "{schema.name}.{view.name}" is invalid: {exc}',
                "XX000",
            ) from exc

        # Check every table/view referenced by the definition against the
        # caller's grants. A view grant alone must not expose a base table the
        # caller cannot read directly.
        _rewrite_tables(expression, self)

        alias = table.args.get("alias")
        if alias is None:
            alias = exp.TableAlias(this=exp.to_identifier(view.name))

        return exp.Subquery(this=expression, alias=alias.copy())

    @staticmethod
    def _empty_pg_keywords(table: exp.Table):
        expression = sqlglot.parse_one(
            "select cast(null as varchar) as word, "
            "cast(null as varchar) as catcode, "
            "cast(null as varchar) as catdesc where 1 = 0",
            read=MdtpDuckDB,
        )

        alias = table.args.get("alias")
        if alias is None:
            alias = exp.TableAlias(this=exp.to_identifier("pg_get_keywords"))

        return exp.Subquery(this=expression, alias=alias.copy())

    @staticmethod
    def _reject_function(table: exp.Table):
        function = table.this

        if isinstance(function, exp.Func):
            name = function.sql_name()
        else:
            name = getattr(function, "this", None) or getattr(function, "name", "")
        name = str(name)

        if name.lower() in FORBIDDEN_FUNCTIONS:
            raise RewriteError(
                f"function {name}() is not allowed",
                "42501",
            )

        return None


def _check_functions(expression: exp.Expression) -> None:
    """Block forbidden functions anywhere, including nested calls."""
    for function in expression.find_all(exp.Anonymous):
        name = str(function.this).lower()
        if name in FORBIDDEN_FUNCTIONS:
            raise RewriteError(
                f"function {name}() is not allowed",
                "42501",
            )

    for pragma in expression.find_all(exp.Pragma):
        target = pragma.this
        if isinstance(target, exp.EQ):
            target = target.this
        name = getattr(target, "name", "").lower()
        if name in FORBIDDEN_FUNCTIONS:
            raise RewriteError(
                f"function {name}() is not allowed",
                "42501",
            )


def temp_table_ddl(
    sql: str,
    *,
    expression=None,
) -> tuple[str, str] | None:
    """Return ("create"|"drop", lowercase name) for unqualified TEMP DDL."""

    if expression is None:
        text = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
        text = re.sub(r"--[^\n]*", "", text).strip().rstrip(";").strip()
        if not text:
            return None
        try:
            expression = sqlglot.parse_one(text, read=MdtpDuckDB)
        except SqlglotError:
            return None

    if isinstance(expression, exp.Create) and (expression.kind or "").upper() == "TABLE":
        properties = expression.args.get("properties")
        temporary = bool(
            properties
            and any(
                isinstance(prop, exp.TemporaryProperty)
                for prop in properties.expressions
            )
        )
        if not temporary:
            return None
        target = expression.this
        if isinstance(target, exp.Schema):
            target = target.this
        if (
            isinstance(target, exp.Table)
            and target.name
            and not target.args.get("db")
            and not target.args.get("catalog")
        ):
            return ("create", target.name.lower())
        return None

    if isinstance(expression, exp.Drop) and (expression.kind or "").upper() == "TABLE":
        target = expression.this
        if isinstance(target, exp.Schema):
            target = target.this
        if (
            isinstance(target, exp.Table)
            and target.name
            and not target.args.get("db")
            and not target.args.get("catalog")
        ):
            return ("drop", target.name.lower())
    return None


def _persist_temp_create(expression: exp.Expression) -> None:
    """
    Turn `CREATE TEMP TABLE` into a regular table in the session database.

    Temporary tables live in a per-session DuckDB file, so the process can be
    closed on idle and reopened with the same tables.
    """
    if not isinstance(expression, exp.Create):
        return
    if (expression.kind or "").upper() != "TABLE":
        return

    properties = expression.args.get("properties")
    if not properties:
        return

    expressions = properties.expressions
    kept = [
        prop
        for prop in expressions
        if not isinstance(prop, exp.TemporaryProperty)
    ]
    if len(kept) == len(expressions):
        return

    expression.set(
        "properties",
        exp.Properties(expressions=kept) if kept else None,
    )
    expression.meta["mdp_temp_table"] = True


def _check_statement(expression: exp.Expression, temp_tables: set[str]) -> None:
    """Only analytical queries and temporary tables are allowed."""

    _check_extension_settings(expression)

    if isinstance(expression, _SELECT_TYPES) or isinstance(expression, _OTHER_ALLOWED):
        return

    if isinstance(expression, exp.Create):
        kind = (expression.kind or "").upper()
        if kind != "TABLE":
            raise RewriteError(f"CREATE {kind} is not supported", "0A000")

        if expression.meta.get("mdp_temp_table"):
            return

        raise RewriteError(
            "only CREATE TEMP TABLE ... AS SELECT is supported",
            "0A000",
        )

    if isinstance(expression, exp.Drop):
        return

    if isinstance(expression, (exp.Insert, exp.Update, exp.Delete)):
        target = expression.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table) and target.name.lower() in temp_tables:
            return
        raise RewriteError("only temporary tables can be modified", "0A000")

    raise RewriteError(
        f"statement is not supported: {type(expression).__name__}",
        "0A000",
    )


def _is_target_table(table: exp.Table) -> bool:
    """True when the table is the target of CREATE/DROP/INSERT/..."""
    node = table
    parent = table.parent

    # Column lists wrap the target: CREATE TABLE t (a INT), INSERT INTO t (a).
    while isinstance(parent, exp.Schema):
        node = parent
        parent = parent.parent

    return isinstance(parent, _TARGET_TYPES) and parent.this is node


def _cte_names(scope) -> set[str]:
    return {
        str(name).lower()
        for name in getattr(scope, "cte_sources", {})
    }


def _is_cte_reference(table: exp.Table, cte_names: set[str]) -> bool:
    """True for a single-part table reference resolved to a CTE."""
    if table.args.get("db") is not None or table.args.get("catalog") is not None:
        return False
    return table.name.lower() in cte_names


def _rewrite_tables(expression: exp.Expression, resolver: TableResolver) -> None:
    # CTE names are SQL-scoped: a CTE shadows a catalog table only inside the
    # query/subquery where it is visible. sqlglot's scopes give us exactly that
    # visibility, including nested, recursive and correlated subqueries.
    try:
        scopes = traverse_scope(expression)
    except Exception:
        scopes = []

    if scopes:
        seen: set[int] = set()
        replaced_schema_tables: set[tuple[str, str]] = set()
        for scope in scopes:
            cte_names = _cte_names(scope)
            for table in list(scope.tables):
                if id(table) in seen:
                    continue
                seen.add(id(table))

                # Do not rewrite the target of DDL/DML.
                if _is_target_table(table):
                    continue
                if _is_cte_reference(table, cte_names):
                    continue

                replacement = resolver.resolve(table)
                if replacement is not None:
                    if (
                        resolver.implicit_alias
                        and table.args.get("alias") is None
                        and table.db
                    ):
                        replaced_schema_tables.add(
                            (table.db.lower(), table.name.lower())
                        )
                    table.replace(replacement)
        if replaced_schema_tables:
            for column in expression.find_all(exp.Column):
                db = column.args.get("db")
                table = column.args.get("table")
                if db is not None and table is not None:
                    key = (db.name.lower(), table.name.lower())
                    if key in replaced_schema_tables:
                        column.set("db", None)
                        column.set("catalog", None)
        return

    # Fallback for statements that sqlglot's scope builder does not cover.
    for table in list(expression.find_all(exp.Table)):
        if _is_target_table(table):
            continue

        replacement = resolver.resolve(table)
        if replacement is not None:
            table.replace(replacement)


_EXPLAIN = re.compile(
    r"^\s*(?P<prefix>EXPLAIN(?:\s+ANALYZE)?(?:\s*\([^)]*\))?)\s+"
    r"(?P<query>.+)$",
    re.IGNORECASE | re.DOTALL,
)


def rewrite_sql(
    sql: str,
    metadata: Metadata,
    context: SessionContext | None = None,
    temp_tables=None,
    enforce_permissions: bool = True,
    implicit_alias: bool = False,
    partition_log: list | None = None,
    trace=None,
) -> str:
    """
    Rewrite a query against the catalog.

    Raises RewriteError (with SQLSTATE) for an unknown table, a permission
    denial, an unsupported statement, and so on.
    """
    context = context or SessionContext()
    temp = {name.lower() for name in (temp_tables or ())}

    text = sql.strip()
    if not text:
        raise RewriteError("empty statement", "42601")

    from mdtpdb.sql.string_type_gate import (
        StringTypeGateError,
        validate_unbounded_string_types,
    )

    with trace_stage(trace, "parse"):
        try:
            validate_unbounded_string_types(text)
        except StringTypeGateError as exc:
            raise RewriteError(str(exc), "0A000") from exc

        # sqlglot's DuckDB dialect reports EXPLAIN as an opaque Command, so
        # rewrite the explained statement first and put the prefix back. This
        # keeps table resolution, permission checks and the temp-table rules
        # intact, including for EXPLAIN ANALYZE.
        explain = _EXPLAIN.match(text)
        if explain is None:
            try:
                statements = [
                    statement
                    for statement in sqlglot.parse(text, read=MdtpDuckDB)
                    if statement is not None
                    and not isinstance(statement, exp.Semicolon)
                ]
            except SqlglotError as exc:
                raise RewriteError(f"syntax error: {exc}", "42601") from exc

            if len(statements) != 1:
                raise RewriteError(
                    "only one statement per query is supported",
                    "42601",
                )

            expression = statements[0]

    if explain is not None:
        try:
            inner = rewrite_sql(
                explain.group("query"),
                metadata,
                context,
                temp_tables=temp,
                enforce_permissions=enforce_permissions,
                implicit_alias=implicit_alias,
                partition_log=partition_log,
                trace=trace,
            )
        except RewriteError as exc:
            if (
                exc.code == "0A000"
                and "only temporary tables can be modified" in str(exc)
            ):
                raise RewriteError(
                    "EXPLAIN is not supported for permanent INSERT/UPDATE/DELETE: "
                    "these statements run asynchronously in the DML queue. "
                    "Submit the statement without EXPLAIN; after it completes, "
                    "inspect mdp.dml_queue and mdp.query_profiles/"
                    "mdp.query_profile_plan_nodes using its operation_id.",
                    "0A000",
                ) from exc
            raise
        return f"{explain.group('prefix')} {inner}"

    with trace_stage(trace, "rewrite"):
        rewrite_postgres_array_type_aliases(expression)
        rewrite_pg_uint_type_aliases(expression)

        # DESCRIBE <table> cannot point at read_parquet(...) directly; rewrite
        # it to DESCRIBE SELECT * FROM <table> so the table replacement is valid.
        if isinstance(expression, exp.Describe) and isinstance(
            expression.this, exp.Table
        ):
            table = expression.this.copy()
            select = exp.Select(
                expressions=[exp.Star()],
                from_=exp.From(this=table),
            )
            expression.set("this", select)

        _persist_temp_create(expression)
        _check_statement(expression, temp)
        _check_functions(expression)

        permissions = (
            PermissionChecker(metadata, context.user)
            if enforce_permissions
            else PermissionChecker(metadata, None)
        )
        resolver = TableResolver(
            metadata,
            context,
            permissions,
            temp,
            implicit_alias=implicit_alias,
            partition_log=partition_log,
        )

        _rewrite_tables(expression, resolver)

        return expression.sql(dialect=MdtpDuckDB)
