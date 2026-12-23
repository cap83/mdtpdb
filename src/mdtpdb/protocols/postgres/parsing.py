# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL frontend parsing and classification helpers."""

from __future__ import annotations

import re
from datetime import date, datetime, time as datetime_time, timedelta
from decimal import Decimal

import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.catalog.api.commands import AlterDefaultPrivileges, CommandError
from mdtpdb.protocols.postgres.text import strip_sql_comments
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.rewrite import RewriteError

_CLIENT_SETTINGS = frozenset(
    {
        "application_name",
        "client_encoding",
        "extra_float_digits",
        "search_path",
        "statement_timeout",
        "lock_timeout",
        "idle_in_transaction_session_timeout",
        "timezone",
        "datestyle",
        "intervalstyle",
        "standard_conforming_strings",
        "bytea_output",
        "default_transaction_isolation",
        "default_transaction_read_only",
        "synchronous_commit",
        "work_mem",
        "maintenance_work_mem",
        "jit",
        "row_security",
        "session_authorization",
        "role",
        "xmloption",
        "check_function_bodies",
    }
)


_CURRENT_SCHEMA = re.compile(
    r"^\s*select\s+current_schema\s*\(\s*\)\s*;?\s*$",
    re.IGNORECASE,
)

# `SELECT mdp_cancel('<session_id>')` cancels a running query. The session
# id is visible in mdp.sessions.
_CANCEL_QUERY = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_cancel\s*\(\s*'([^']+)'\s*\)\s*;?\s*$",
    re.IGNORECASE,
)

_KILL_QUERY = re.compile(
    r"^\s*kill\s+(?:(?:'([^']+)')|([0-9a-fA-F-]{36}))\s*;?\s*$",
    re.IGNORECASE,
)
_KILL_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_kill\s*\(\s*'([^']+)'\s*\)\s*;?\s*$",
    re.IGNORECASE,
)


_INFO_FUNCTIONS = frozenset(
    {
        "mdp_version",
        "mdp_session_id",
        "mdp_current_user",
        "mdp_current_database",
        "mdp_current_schema",
        "mdp_uptime_seconds",
        "mdp_catalog_version",
        "mdp_refresh_metadata",
        "mdp_is_superuser",
    }
)





def _is_comment_only(sql: str) -> bool:
    """True for a statement that contains nothing but SQL comments."""
    return not strip_sql_comments(sql).strip()


_CATALOG_SCHEMAS = frozenset({"pg_catalog", "information_schema"})
# Relations exposed by DataFusion/MDTPDB. Unknown catalog names get an empty
# typed stub instead of a host-level "relation does not exist" error.
_KNOWN_CATALOG_RELATIONS = frozenset(
    {
        "pg_aggregate", "pg_am", "pg_amop", "pg_amproc", "pg_attrdef",
        "pg_attribute", "pg_authid", "pg_auth_members", "pg_cast",
        "pg_class", "pg_collation", "pg_constraint", "pg_conversion",
        "pg_database", "pg_default_acl", "pg_depend", "pg_description",
        "pg_enum", "pg_extension", "pg_foreign_data_wrapper",
        "pg_foreign_server", "pg_foreign_table", "pg_index", "pg_indexes",
        "pg_inherits", "pg_init_privs", "pg_language", "pg_locks",
        "pg_matviews", "pg_namespace", "pg_opclass", "pg_operator",
        "pg_opfamily", "pg_partitioned_table", "pg_policy", "pg_proc",
        "pg_publication", "pg_range", "pg_rewrite", "pg_roles", "pg_rules",
        "pg_sequence", "pg_settings", "pg_shadow", "pg_shdescription",
        "pg_stat_activity", "pg_stat_all_tables", "pg_stat_database",
        "pg_tablespace", "pg_transform", "pg_trigger", "pg_ts_config",
        "pg_ts_dict", "pg_ts_parser", "pg_ts_template", "pg_type",
        "pg_user", "pg_views", "schemata", "tables", "columns", "views",
        "routines", "parameters", "sequences", "table_constraints",
        "key_column_usage", "referential_constraints", "check_constraints",
        "triggers", "element_types", "domains", "udt_privileges",
    }
)
_CATALOG_INT_COLUMNS = frozenset(
    {
        "oid", "relid", "attrelid", "attnum", "relnamespace", "reltype",
        "relowner", "nspowner", "datdba", "typid", "typrelid", "typnamespace",
        "typowner", "conrelid", "confrelid", "indrelid", "indexrelid",
        "objoid", "classoid", "objsubid", "count", "n", "rows", "size",
        "size_bytes", "number", "position",
    }
)
_CATALOG_BOOL_COLUMNS = frozenset(
    {
        "isnull", "notnull", "is_visible", "is_identity", "is_generated",
        "is_nullable", "is_insertable_into", "is_typed", "is_updatable",
        "is_foreign", "is_partition", "is_shared", "is_temp", "is_temporary",
    }
)


def _catalog_only_expression(sql: str):
    """Parse a SELECT that references only pg_catalog/information_schema."""
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return None
    if not isinstance(expression, exp.Select):
        return None
    tables = list(expression.find_all(exp.Table))
    if not tables:
        return None
    for table in tables:
        database = table.args.get("db")
        database = (database.name if database is not None else "").lower()
        if database not in _CATALOG_SCHEMAS:
            return None
    return expression


def catalog_fallback_table(sql: str) -> pa.Table | None:
    """Return an empty, typed result for an unsupported catalog query.

    This is the last line of defence for DBeaver/JDBC metadata queries: a
    missing or unsupported catalog relation should not surface as an opaque
    driver error. The projection names are kept so prepared statements still
    receive a valid row description.
    """
    expression = _catalog_only_expression(sql)
    if expression is None:
        return None
    fields = []
    for projection in expression.expressions:
        if isinstance(projection, exp.Star):
            return None
        name = projection.alias_or_name
        if not name:
            return None
        lowered = name.lower()
        if lowered in _CATALOG_INT_COLUMNS:
            fields.append((name, pa.int64()))
        elif lowered in _CATALOG_BOOL_COLUMNS:
            fields.append((name, pa.bool_()))
        else:
            fields.append((name, pa.string()))
    if not fields:
        return None
    arrays = [pa.array([], type=typ) for _, typ in fields]
    return pa.table(arrays, names=[name for name, _ in fields])


def unknown_catalog_relation(sql: str) -> bool:
    """True when a catalog-only query references a relation we do not expose."""
    expression = _catalog_only_expression(sql)
    if expression is None:
        return False
    for table in expression.find_all(exp.Table):
        if (table.name or "").lower() not in _KNOWN_CATALOG_RELATIONS:
            return True
    return False


# Before the first password change, DBeaver must be able to finish its
# handshake and open a SQL editor. These are the only statements allowed:
# session setup, identity/version probes and PostgreSQL/catalog metadata.
# User data queries stay blocked until ALTER USER succeeds.




def _cancel_target(sql: str) -> str | None:
    match = _CANCEL_QUERY.match(sql)
    return match.group(1) if match else None


def _kill_target(sql: str) -> str | None:
    match = _KILL_QUERY.match(sql)
    if match is not None:
        return match.group(1) or match.group(2)
    match = _KILL_CALL.match(sql)
    return match.group(1) if match else None




# DataFusion (inside riffq) rejects ALTER DEFAULT PRIVILEGES before the host
# sees it. This function is the PG-safe interface:
#   SELECT mdp_alter_default_privileges(
#       'GRANT', 'TABLES', 'SELECT', 'alice', 'bob', 'public');
_DEFAULT_PRIVILEGES_CALL = re.compile(
    r"^\s*select\s+mdp_alter_default_privileges\s*\(\s*"
    r"'(?P<action>[^']*)'\s*,\s*"
    r"'(?P<kind>[^']*)'\s*,\s*"
    r"'(?P<privileges>[^']*)'\s*,\s*"
    r"'(?P<grantee>[^']*)'"
    r"(?:\s*,\s*'(?P<owner>[^']*)')?"
    r"(?:\s*,\s*'(?P<schemas>[^']*)')?"
    r"\s*\)\s*;?\s*$",
    re.IGNORECASE,
)


_QUERY_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_query\s*\(\s*"
    r"'(?P<sql>(?:[^']|'')*)'\s*\)\s*;?\s*$",
    re.IGNORECASE,
)


def _query_call(sql: str) -> str | None:
    """Decode the inner SQL of SELECT mdp_query('<sql>')."""
    match = _QUERY_CALL.match(sql)
    if match is None:
        return None
    return match.group("sql").replace("''", "'")


_IMPORT_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_import_duckdb\s*\(\s*"
    r"'(?P<path>(?:[^']|'')*)'"
    r"(?:\s*,\s*'(?P<name>(?:[^']|'')*)')?"
    r"\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _import_call(sql: str):
    """Decode SELECT mdp_import_duckdb('path'[, 'database'])."""
    match = _IMPORT_CALL.match(sql)
    if match is None:
        return None
    return (
        match.group("path").replace("''", "'"),
        (match.group("name") or "").replace("''", "'").strip() or None,
    )


_BACKUP_METADATA_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_backup_metadata\s*\(\s*"
    r"'(?P<path>(?:[^']|'')*)'"
    r"\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _backup_metadata_call(sql: str) -> str | None:
    """Decode SELECT mdp_backup_metadata('<server path>')."""
    match = _BACKUP_METADATA_CALL.match(sql)
    if match is None:
        return None
    return match.group("path").replace("''", "'")


def _default_privileges_call(sql: str):
    match = _DEFAULT_PRIVILEGES_CALL.match(sql)
    if match is None:
        return None

    kind = match.group("kind").strip().upper()
    if kind not in ("TABLES", "SCHEMAS"):
        raise CommandError(
            "mdp_alter_default_privileges: kind must be TABLES or SCHEMAS"
        )

    action = match.group("action").strip().upper()
    if action not in ("GRANT", "REVOKE"):
        raise CommandError(
            "mdp_alter_default_privileges: action must be GRANT or REVOKE"
        )

    owner = (match.group("owner") or "").strip() or None
    schemas = [
        name.strip()
        for name in (match.group("schemas") or "").split(",")
        if name.strip()
    ]
    grantees = [
        name.strip()
        for name in match.group("grantee").split(",")
        if name.strip()
    ]
    privileges = [
        name.strip().upper()
        for name in match.group("privileges").split(",")
        if name.strip()
    ]

    return AlterDefaultPrivileges(
        owner=owner,
        schemas=schemas,
        privileges=privileges,
        object_kind="table" if kind == "TABLES" else "schema",
        grantees=grantees,
        revoke=action == "REVOKE",
    )


def _is_client_setting(sql: str) -> bool:
    """True for PG client settings that should be accepted as no-ops."""
    text = sql.strip().lower()

    # Forms sqlglot parses as a generic Command.
    if re.match(r"set\s+time\s+zone\b", text):
        return True
    if re.match(r"set\s+session\s+characteristics\s+as\s+transaction\b", text):
        return True
    if re.match(r"set\s+names\b", text):
        return True
    if re.match(r"set\s+session\s+authorization\b", text):
        return True

    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return False

    if not isinstance(expression, exp.Set):
        return False

    items = expression.args.get("expressions") or []
    if len(items) != 1:
        return False

    assignment = items[0].this
    if not isinstance(assignment, exp.EQ):
        return False
    if not isinstance(assignment.this, exp.Column):
        return False

    return assignment.this.name.lower() in _CLIENT_SETTINGS


_SHOW_SETTING = re.compile(
    r"^\s*show\s+(?P<name>[a-z_ ]+?)\s*;?\s*$",
    re.IGNORECASE,
)

_SHOW_VALUES = {
    "standard_conforming_strings": ("standard_conforming_strings", "on"),
    "search_path": ("search_path", "public"),
    "server_version": ("server_version", "15.0"),
    "server_version_num": ("server_version_num", "150000"),
    "client_encoding": ("client_encoding", "UTF8"),
    "datestyle": ("DateStyle", "ISO, MDY"),
    "timezone": ("TimeZone", "UTC"),
    "time zone": ("TimeZone", "UTC"),
    "search_path": ("search_path", "public"),
    "application_name": ("application_name", "DBeaver"),
    "transaction_isolation": ("transaction_isolation", "read committed"),
    "transaction isolation level": ("transaction_isolation", "read committed"),
    "integer_datetimes": ("integer_datetimes", "on"),
    "extra_float_digits": ("extra_float_digits", "3"),
}


def _show_setting(sql: str):
    """DBeaver/JDBC reads these PG settings during startup."""
    match = _SHOW_SETTING.match(sql)
    if match is None:
        return None
    name = " ".join(match.group("name").lower().split())
    return _SHOW_VALUES.get(name)






def _temp_table_ddl(sql: str):
    """Return ("create"|"drop", lowercase name) for unqualified TEMP DDL."""
    text = strip_sql_comments(sql).strip().rstrip(";").strip()
    if not text:
        return None
    try:
        expression = sqlglot.parse_one(text, read=MdtpDuckDB)
    except Exception:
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




def _transaction_tag(sql: str) -> str:
    statement = sql.strip().lower().rstrip(";")
    if statement == "begin" or statement.startswith("start transaction"):
        return "BEGIN"
    if statement == "commit" or statement == "end":
        return "COMMIT"
    if statement == "savepoint" or statement.startswith("savepoint "):
        return "SAVEPOINT"
    if statement.startswith("release"):
        return "RELEASE"
    if (
        statement == "rollback"
        or statement == "abort"
        or statement.startswith("rollback to")
    ):
        return "ROLLBACK"
    return "BEGIN"


def _discard_tag(sql: str) -> str | None:
    """Return the PostgreSQL command tag for DISCARD, or None."""
    statement = strip_sql_comments(sql).strip().lower().rstrip(";")
    if not statement.startswith("discard "):
        return None
    target = statement[len("discard ") :].strip()
    if target not in {"all", "plans", "sequences", "temp", "temporary"}:
        return None
    return f"DISCARD {target.upper()}"


def _deallocate_tag(sql: str) -> str | None:
    """Return the PostgreSQL command tag for DEALLOCATE, or None."""
    statement = strip_sql_comments(sql).strip().lower().rstrip(";")
    if statement != "deallocate" and not statement.startswith("deallocate "):
        return None
    return "DEALLOCATE"


_DML_WAL_RESET_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_dml_wal_reset\s*"
    r"\(\s*'([^']*)'\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _dml_wal_reset_call(sql: str) -> str | None:
    match = _DML_WAL_RESET_CALL.match(sql)
    return match.group(1) if match is not None else None




def _sql_literal(value) -> str:
    """Render one bound value as a safely quoted SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        return "'" + value.isoformat(sep=" ") + "'"
    if isinstance(value, (date, datetime_time)):
        return "'" + value.isoformat() + "'"
    if isinstance(value, timedelta):
        return "'" + str(value) + "'"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'" + bytes(value).hex() + "'"
    text = str(value).replace("'", "''")
    return "'" + text + "'"


def _bind_sql_params(sql: str, args) -> str:
    """Inline ``$n`` bind parameters for the async DML queue.

    PostgreSQL clients (including DBeaver/pgJDBC) often send
    ``INSERT ... VALUES ($1, $2)`` while the queue stores a standalone SQL
    statement for later execution.  The normal session path keeps bound
    parameters native; only permanent DML is materialized here.
    """
    if not args:
        return sql
    values = list(args)

    def replace(match: re.Match) -> str:
        index = int(match.group(1)) - 1
        if index < 0 or index >= len(values):
            raise RewriteError(
                f"missing bind parameter ${index + 1}", "08P01"
            )
        return _sql_literal(values[index])

    return re.sub(r"\$(\d+)", replace, sql)








DML_RESULT_SCHEMA = pa.schema(
    [
        ("status", pa.string()),
        ("operation_id", pa.string()),
        ("kind", pa.string()),
        ("message", pa.string()),
        ("rows_affected", pa.int64()),
    ]
)


def _dml_result_table(job) -> pa.Table:
    status = job.status
    if status == "queued":
        message = f"{job.spec.kind.upper()} queued"
    elif status == "succeeded":
        message = f"{job.spec.kind.upper()} completed"
    else:
        message = f"{job.spec.kind.upper()} {status}"
    return pa.table(
        {
            "status": [status],
            "operation_id": [job.operation_id],
            "kind": [job.spec.kind],
            "message": [message],
            "rows_affected": pa.array([job.rows_affected], type=pa.int64()),
        },
        schema=DML_RESULT_SCHEMA,
    )


def _empty_dml_result() -> pa.Table:
    return pa.Table.from_batches([], schema=DML_RESULT_SCHEMA)
