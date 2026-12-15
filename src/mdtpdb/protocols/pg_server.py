"""
Postgres wire frontend.

Users connect with an ordinary PG client (psql, psycopg, BI) and send SQL
in the DuckDB dialect. The PG connection does not execute SQL itself: on the
first query it logs in to the local Arrow Flight server — gets a session
(a separate process with its own DuckDB) — and then proxies queries there,
returning the result as an Arrow stream.

This scheme is the first step: the PG frontend stays thin, and all data
work goes through a single channel (Flight). When SQL rewriting by the
catalog and permission checks appear, the PG layer will not notice.
"""

import os
import re
import socket
import threading
import time
from datetime import date, datetime, time as datetime_time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

import duckdb
import pyarrow as pa
import riffq
import sqlglot
from sqlglot import exp

from mdtpdb import __version__
from mdtpdb.catalog.commands import (
    AlterDefaultPrivileges,
    CommandError,
    Drop,
    parse_command,
    parse_create_table_as,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.catalog.service import CatalogError
from mdtpdb.core.arrow_align import aligned_reader, aligned_stream_reader
from mdtpdb.core.password_policy import before_password_change_allowed
from mdtpdb.core.dml_queue import parse_dml
from mdtpdb.core.pg_types import normalize_batch_for_pg, normalize_for_pg, normalize_schema_for_pg
from mdtpdb.core.pg_settings import settings_query
from mdtpdb.core.resources import ResourceLimitError, parse_resource_setting
from mdtpdb.catalog.lock import metadata_actor
from mdtpdb.core.sessions_view import is_system_query
from mdtpdb.sql.rewrite import PermissionChecker, RewriteError
from mdtpdb.core.logger import log
from mdtpdb.protocols.flight_client import MdtpFlightClient
from mdtpdb.protocols.pg_tls import PgTlsProxy

# Transaction control commands: a session holds no transactions, so
# we answer the client "ok" with an empty result and skip Flight.
_TRANSACTION_CONTROL = (
    "begin",
    "start transaction",
    "commit",
    "rollback",
    "end",
    "abort",
)

# Settings that psql, DBeaver and the JDBC driver send when connecting. They
# make no sense for the DuckDB session, so they are answered with an empty
# result instead of being forwarded (DuckDB would reject unknown settings).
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
    r"^\s*select\s+mdp_kill\s*\(\s*'([^']+)'\s*\)\s*;?\s*$",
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

_INFO_CALL = re.compile(
    r"^\s*select\s+(?P<name>mdp_(?:version|session_id|current_user|"
    r"current_database|current_schema|uptime_seconds|catalog_version|"
    r"refresh_metadata|is_superuser))\s*\(\s*\)\s*"
    r"(?:as\s+(?P<alias>[a-z_][a-z0-9_$]*))?\s*;?\s*$",
    re.IGNORECASE,
)


def _strip_sql_comments(sql: str) -> str:
    """Remove comments for lightweight command detection only."""
    text = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", text)


def _is_comment_only(sql: str) -> bool:
    """True for a statement that contains nothing but SQL comments."""
    return not _strip_sql_comments(sql).strip()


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


def _info_call(sql: str):
    match = _INFO_CALL.match(_strip_sql_comments(sql))
    if match is None:
        return None
    return match.group("name").lower(), match.group("alias")


def _cancel_target(sql: str) -> str | None:
    match = _CANCEL_QUERY.match(sql)
    return match.group(1) if match else None


def _kill_target(sql: str) -> str | None:
    match = _KILL_QUERY.match(sql)
    if match is not None:
        return match.group(1) or match.group(2)
    match = _KILL_CALL.match(sql)
    return match.group(1) if match else None


_USER_NAME = r'(?:"(?P<quoted>[^"]+)"|(?P<plain>[A-Za-z_][A-Za-z0-9_.-]*))'
_CREATE_USER = re.compile(
    rf"^\s*create\s+user\s+{_USER_NAME}\s+"
    r"(?:with\s+)?password\s+'(?P<password>(?:''|[^'])*)'"
    r"(?:\s+(?P<superuser>superuser))?\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_USER = re.compile(
    rf"^\s*alter\s+user\s+{_USER_NAME}\s+"
    r"(?:with\s+)?password\s+'(?P<password>(?:''|[^'])*)'\s*;?\s*$",
    re.IGNORECASE,
)

_ROLE_IDENT = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_.-]*)'
_CREATE_ROLE = re.compile(
    rf"^\s*create\s+role\s+(?P<role>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_DROP_ROLE = re.compile(
    rf"^\s*drop\s+role\s+(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<role>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_ROLE_MEMBERSHIP = re.compile(
    rf"^\s*(?P<action>grant|revoke)\s+(?P<role>{_ROLE_IDENT})\s+"
    rf"(?P<direction>to|from)\s+(?P<user>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)


def _role_command(sql: str) -> dict | None:
    """Parse CREATE/DROP ROLE and GRANT/REVOKE role membership."""
    sql = _strip_sql_comments(sql).strip()
    match = _CREATE_ROLE.match(sql)
    if match is not None:
        return {
            "kind": "create",
            "role": match.group("role").strip('"'),
        }
    match = _DROP_ROLE.match(sql)
    if match is not None:
        return {
            "kind": "drop",
            "role": match.group("role").strip('"'),
            "if_exists": bool(match.group("if_exists")),
        }
    match = _ROLE_MEMBERSHIP.match(sql)
    if match is not None:
        return {
            "kind": match.group("action").lower(),
            "role": match.group("role").strip('"'),
            "user": match.group("user").strip('"'),
        }
    return None


def _user_command(sql: str) -> dict | None:
    """Parse CREATE USER / ALTER USER ... PASSWORD statements."""
    sql = _strip_sql_comments(sql).strip()
    match = _CREATE_USER.match(sql)
    if match is not None:
        name = match.group("quoted") or match.group("plain")
        return {
            "kind": "create",
            "name": name,
            "password": match.group("password").replace("''", "'"),
            "superuser": bool(match.group("superuser")),
        }
    match = _ALTER_USER.match(sql)
    if match is not None:
        name = match.group("quoted") or match.group("plain")
        return {
            "kind": "alter",
            "name": name,
            "password": match.group("password").replace("''", "'"),
        }
    return None


def _redact_sql(sql: str) -> str:
    """Do not write passwords from user-management SQL to logs."""
    return re.sub(
        r"""(?is)(password\s+)(?:'(?:''|[^'])*'|"[^"]*"|\S+)""",
        r"\1'***'",
        sql,
    )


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


_PLAIN_DML = re.compile(
    r"^\s*(?:insert|update|delete|merge)\b",
    re.IGNORECASE,
)
_RETURNING = re.compile(r"\breturning\b", re.IGNORECASE)


def _is_plain_dml(sql: str) -> bool:
    """DML without RETURNING has no result set in PostgreSQL.

    DuckDB exposes an ``INSERT ...`` row count as a one-column Arrow result.
    Sending that through the extended protocol after a Describe with no
    fields makes pgJDBC raise "resultset tuples, but no field structure".
    """
    text = _strip_sql_comments(sql)
    return bool(_PLAIN_DML.match(text)) and not _RETURNING.search(text)


def _temp_table_ddl(sql: str):
    """Return ("create"|"drop", lowercase name) for unqualified TEMP DDL."""
    text = _strip_sql_comments(sql).strip().rstrip(";").strip()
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


def _is_transaction_control(sql: str) -> bool:
    statement = sql.strip().lower().rstrip(";")
    return any(
        statement == prefix or statement.startswith(prefix + " ")
        for prefix in _TRANSACTION_CONTROL
    )


def _transaction_tag(sql: str) -> str:
    statement = sql.strip().lower().rstrip(";")
    if statement == "begin" or statement.startswith("start transaction"):
        return "BEGIN"
    if statement == "commit" or statement == "end":
        return "COMMIT"
    if statement == "rollback" or statement == "abort":
        return "ROLLBACK"
    return "BEGIN"


_DML_WAL_RESET_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_dml_wal_reset\s*"
    r"\(\s*'([^']*)'\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _dml_wal_reset_call(sql: str) -> str | None:
    match = _DML_WAL_RESET_CALL.match(sql)
    return match.group(1) if match is not None else None


_SQLSTATE_PREFIX = re.compile(r"^([0-9A-Z]{5}):\s*(.*)$", re.DOTALL)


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


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()

    # Flight appends ". Detail: Python exception: <traceback>" to the error.
    text = text.split(" Detail:", 1)[0]

    return text.splitlines()[0][:500]


def _split_sqlstate(message: str) -> tuple[str, str]:
    """A worker message looks like `42P01: relation ...`."""
    match = _SQLSTATE_PREFIX.match(message)
    if match:
        return match.group(1), match.group(2)
    return "XX000", message


def _empty_reader() -> pa.RecordBatchReader:
    schema = pa.schema([])
    batch = pa.RecordBatch.from_arrays([], schema=schema)
    return pa.RecordBatchReader.from_batches(schema, [batch])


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


class MdtpPostgresConnection(riffq.BaseConnection):
    """One client PG connection = one Flight session."""

    server = None  # injected by the MdtpPostgresServer factory

    def __init__(self, conn_id: int, executor) -> None:
        super().__init__(conn_id, executor)
        self.user: Optional[str] = None
        self.password: Optional[str] = None
        self.database: Optional[str] = None
        self.client_addr: Optional[str] = None
        self._session_id: Optional[str] = None
        self._client: Optional[MdtpFlightClient] = None
        self.client_metadata: dict = {}
        self._lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_reader = None
        self._session_query_active = False
        self._active_sql: Optional[str] = None
        self._active_schema = None
        self._temp_tables: set[str] = set()

    # --- lifecycle --------------------------------------------------------

    def handle_connect(
        self,
        ip: str,
        port: int,
        server_name: str = None,
        metadata=None,
        callback: Callable[..., None] = lambda *a, **k: None,
    ) -> None:
        self.client_addr = f"{ip}:{port}"
        self.client_metadata = metadata or {}
        register = getattr(self.server, "register_pg_connection", None)
        if register is not None:
            register(ip, port, self)
        return callback(True)

    def handle_auth(
        self,
        user: str,
        password: str,
        host: str,
        database: Optional[str] = None,
        callback: Callable[..., None] = lambda *a, **k: None,
    ) -> None:
        ok = False
        try:
            ok = bool(self.server.authenticate(user or "", password or ""))
        except Exception:
            log.exception("pg: authentication error for user %r", user)

        if ok:
            self.user = user
            self.password = password
            self.database = database
            log.info("pg: auth ok user=%s database=%s", user, database)
        else:
            log.warning("pg: auth failed user=%s database=%s", user, database)
            metrics = getattr(self.server, "metrics", None)
            if metrics is not None:
                metrics.auth_failure("invalid")

        callback(ok)

    def handle_query(
        self,
        sql: str,
        callback: Callable[..., None] = lambda *a, **k: None,
        **kwargs,
    ) -> None:
        # riffq calls the handler on a single thread; a long query would otherwise
        # block the other connections (including session monitoring).
        self.executor.submit(self._run_query, sql, callback, **kwargs)

    def _run_query(
        self,
        sql: str,
        callback: Callable[..., None],
        **kwargs,
    ) -> None:
        metrics = getattr(self.server, "metrics", None)
        started = time.perf_counter()
        status = "ok"
        code: str | None = None

        if metrics is not None:
            metrics.query_started("pg")

        def observed(*args, **kwargs):
            nonlocal status, code
            payload = args[0] if args else None
            if kwargs.get("is_error") or (
                isinstance(payload, tuple) and payload and payload[0] == "ERROR"
            ):
                status = "error"
                if isinstance(payload, tuple) and len(payload) > 1:
                    code = str(payload[1])
            return callback(*args, **kwargs)

        try:
            with metadata_actor(
                session_id=self._session_id,
                user=self.user,
                query=_redact_sql(sql),
            ):
                self._handle_query(sql, observed, **kwargs)
        except Exception:
            status = "error"
            code = code or "XX000"
            log.exception("pg: unhandled query error")
            try:
                observed(("ERROR", "XX000", "internal error"), is_error=True)
            except Exception:
                log.exception("pg: failed to report error")
        finally:
            if metrics is not None:
                metrics.query_finished(
                    "pg",
                    status,
                    time.perf_counter() - started,
                    code,
                )

    def _handle_query(
        self,
        sql: str,
        callback: Callable[..., None] = lambda *a, **k: None,
        **kwargs,
    ) -> None:
        log.info("pg: query user=%s sql=%s", self.user, _redact_sql(sql.strip()))
        self.server.record_query()
        temp_effect = (
            None if kwargs.get("do_describe") else _temp_table_ddl(sql)
        )

        viewdef = _viewdef_call(sql)
        if viewdef is not None:
            self._handle_viewdef(viewdef, callback)
            return

        type_oid = _type_info_oid(sql, kwargs.get("query_args"))
        if type_oid is not None:
            self._handle_type_info(type_oid, callback)
            return

        user_command = _user_command(sql)
        if user_command is not None:
            if kwargs.get("do_describe"):
                self.send_reader(_empty_reader(), callback)
                return
            self._handle_user_command(user_command, callback)
            return

        if (
            self.server.user_must_change_password(self.user)
            and not before_password_change_allowed(sql)
        ):
            self.server.record_error()
            callback(
                (
                    "ERROR",
                    "28000",
                    "password change required: "
                    "ALTER USER current_user WITH PASSWORD '<new password>'",
                ),
                is_error=True,
            )
            return

        role_command = _role_command(sql)
        if role_command is not None:
            if kwargs.get("do_describe"):
                self.send_reader(
                    self._arrow_reader(
                        pa.table(
                            {
                                "command": pa.array([], type=pa.string()),
                                "role": pa.array([], type=pa.string()),
                                "user": pa.array([], type=pa.string()),
                                "result": pa.array([], type=pa.string()),
                            }
                        )
                    ),
                    callback,
                )
                return
            self._handle_role_command(role_command, callback)
            return

        # DBeaver may send a trailing `-- comment` as its own extended-protocol
        # statement. PostgreSQL treats that as an empty query, not as a syntax
        # error, so answer with an empty result.
        if _is_comment_only(sql):
            self.send_reader(_empty_reader(), callback)
            return

        if _pg_database_only_query(sql):
            self._handle_pg_database(sql, callback)
            return

        settings = settings_query(sql)
        if settings is not None:
            if kwargs.get("do_describe"):
                settings = settings.slice(0, 0)
            self.send_reader(self._arrow_reader(settings), callback)
            return

        if unknown_catalog_relation(sql):
            stub = catalog_fallback_table(sql)
            if stub is not None:
                log.info("pg: unknown catalog relation stub")
                self.send_reader(self._arrow_reader(stub), callback)
                return

        # Prepared statements call the handler twice: first to describe the
        # result (do_describe=True), then to execute. The describe phase must
        # not run DDL/DML or other side-effecting statements.
        backup_path = _backup_metadata_call(sql)
        if backup_path is not None:
            if kwargs.get("do_describe"):
                self.send_reader(
                    self._arrow_reader(
                        pa.table(
                            {
                                "path": pa.array([], type=pa.string()),
                                "size_bytes": pa.array([], type=pa.int64()),
                                "source_database": pa.array([], type=pa.string()),
                                "snapshot_version": pa.array([], type=pa.int64()),
                            }
                        )
                    ),
                    callback,
                )
                return
            self._handle_backup_metadata(backup_path, callback)
            return

        import_call = _import_call(sql)
        if import_call is not None:
            if kwargs.get("do_describe"):
                # Prepared clients need the result shape, but must not run the
                # import during Describe.
                self.send_reader(
                    self._arrow_reader(
                        pa.table(
                            {
                                "database": pa.array([], type=pa.string()),
                                "schemas": pa.array([], type=pa.int64()),
                                "tables": pa.array([], type=pa.int64()),
                                "rows": pa.array([], type=pa.int64()),
                                "views_skipped": pa.array([], type=pa.int64()),
                                "location": pa.array([], type=pa.string()),
                            }
                        )
                    ),
                    callback,
                )
                return
            self._handle_import_duckdb(*import_call, callback)
            return

        if kwargs.get("do_describe"):
            self._handle_describe(sql, callback)
            return

        reset_confirm = _dml_wal_reset_call(sql)
        if reset_confirm is not None:
            if reset_confirm != "RESET":
                self.server.record_error()
                callback(
                    (
                        "ERROR",
                        "22023",
                        "mdp_dml_wal_reset requires the literal 'RESET'",
                    ),
                    is_error=True,
                )
                return
            if not self.server.is_superuser(self.user):
                self.server.record_error()
                callback(
                    (
                        "ERROR",
                        "42501",
                        "DML WAL reset requires superuser",
                    ),
                    is_error=True,
                )
                return
            try:
                result = self.server.reset_dml_wal(self.user)
            except RewriteError as exc:
                self.server.record_error()
                callback(("ERROR", exc.code, str(exc)), is_error=True)
                return
            table = pa.table(
                {
                    "status": [result["status"]],
                    "archived_path": [result["archived_path"]],
                    "canceled_jobs": [result["canceled_jobs"]],
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
            return

        if (
            temp_effect is not None
            and temp_effect[0] == "drop"
            and temp_effect[1] in self._temp_tables
        ):
            self._handle_temp_drop(sql, temp_effect[1], callback)
            return

        try:
            command = parse_command(sql)
        except CommandError as exc:
            self.server.record_error()
            callback(("ERROR", "42601", str(exc)), is_error=True)
            return

        # Catalog commands run in the parent process: it owns the
        # catalog and publishes a new snapshot after a change.
        if command is not None:
            self._handle_catalog(command, callback, sql=sql)
            return

        # `CREATE TABLE ... AS SELECT` promotes a session result (often a
        # temporary table) into a permanent catalog table.
        create_as = parse_create_table_as(sql)
        if create_as is not None:
            self._handle_create_table_as(create_as, callback)
            return

        try:
            dml_sql = _bind_sql_params(sql, kwargs.get("query_args"))
            dml_job = self.server.submit_dml(
                dml_sql,
                self.user,
                self.database,
                temp_tables=self._temp_tables,
            )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        if dml_job is not None:
            self.send_reader(
                self._arrow_reader(_dml_result_table(dml_job)), callback
            )
            return

        if _is_client_setting(sql):
            self.send_reader(_empty_reader(), callback)
            return

        # riffq answers current_schema() with pg_catalog; DBeaver uses it to
        # pick the initial schema, so report the session default instead.
        if _CURRENT_SCHEMA.match(sql):
            table = pa.table({"current_schema": ["public"]})
            self.send_reader(self._arrow_reader(table), callback)
            return

        show_setting = _show_setting(sql)
        if show_setting is not None:
            column, value = show_setting
            self.send_reader(
                self._arrow_reader(pa.table({column: [value]})),
                callback,
            )
            return

        info_call = _info_call(sql)
        if info_call is not None:
            self._handle_info_call(info_call, callback)
            return

        raw_query = _query_call(sql)
        if raw_query is not None:
            self._handle_raw_query(raw_query, callback)
            return

        cancel_target = _cancel_target(sql)
        if cancel_target is not None:
            self._handle_cancel(cancel_target, callback)
            return

        kill_target = _kill_target(sql)
        if kill_target is not None:
            self._handle_kill(kill_target, callback)
            return

        try:
            default_privileges = _default_privileges_call(sql)
        except CommandError as exc:
            self.server.record_error()
            callback(("ERROR", "42601", str(exc)), is_error=True)
            return

        if default_privileges is not None:
            self._handle_default_privileges(default_privileges, callback)
            return

        # Request for extra resources: SET mdp_memory_limit / threads.
        lowered = sql.lower()
        if "mdp_memory_limit" in lowered or "mdp_threads" in lowered:
            try:
                request = parse_resource_setting(sql)
            except ResourceLimitError as exc:
                self.server.record_error()
                callback(("ERROR", "22023", str(exc)), is_error=True)
                return

            if request is not None:
                self._handle_resource_request(request, callback)
                return

        # Session monitoring: mdp.sessions / mdp.session_metrics.
        if is_system_query(sql):
            try:
                table = self.server.system_query(sql, self.user)
            except RewriteError as exc:
                self.server.record_error()
                callback(("ERROR", exc.code, str(exc)), is_error=True)
                return
            except Exception as exc:
                self.server.record_error()
                code, message = _split_sqlstate(_first_line(exc))
                callback(("ERROR", code, message), is_error=True)
                return

            self.send_reader(self._arrow_reader(table), callback)
            return

        if _is_transaction_control(sql):
            # Transactions are no-ops, but pgJDBC/DBeaver require the
            # PostgreSQL command status (BEGIN/COMMIT/ROLLBACK), not SELECT 0.
            callback(_transaction_tag(sql), is_tag=True)
            return

        try:
            reader = self._reader(sql)
        except Exception as exc:
            fallback = catalog_fallback_table(sql)
            if fallback is not None:
                log.info("pg: catalog fallback: %s", exc)
                self.send_reader(self._arrow_reader(fallback), callback)
                return
            log.info("pg: query failed: %s", exc)
            self.server.record_error()
            # riffq accepts an error only through the callback with is_error=True;
            # an exception from handle_query breaks the connection worker.
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        if temp_effect is not None and temp_effect[0] == "create":
            self._temp_tables.add(temp_effect[1])
        self.send_reader(reader, callback)

    def _handle_backup_metadata(
        self,
        path: str,
        callback: Callable[..., None],
    ) -> None:
        try:
            result = self.server.backup_metadata(path, user=self.user)
            table = pa.table(
                {
                    "path": [result["path"]],
                    "size_bytes": [int(result["size_bytes"])],
                    "source_database": [result["source_database"]],
                    "snapshot_version": [int(result["snapshot_version"])],
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
        except PermissionError as exc:
            self.server.record_error()
            callback(("ERROR", "42501", str(exc)), is_error=True)
        except CatalogError as exc:
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)
        except Exception as exc:
            log.exception("pg: metadata backup failed")
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)

    def _handle_import_duckdb(
        self,
        path: str,
        name: str | None,
        callback: Callable[..., None],
    ) -> None:
        try:
            result = self.server.catalog.import_duckdb(
                path,
                name,
                user=self.user,
            )
            table = pa.table(
                {
                    "database": [result["database"]],
                    "schemas": [result["schemas"]],
                    "tables": [result["tables"]],
                    "rows": [result["rows"]],
                    "views_skipped": [result["views_skipped"]],
                    "location": [result["location"]],
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
        except CatalogError as exc:
            self.server.record_error()
            code = (
                "42501"
                if "permission denied" in str(exc).lower()
                else "XX000"
            )
            callback(("ERROR", code, str(exc)), is_error=True)
        except Exception as exc:
            log.exception("pg: DuckDB import failed")
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)

    def _handle_describe(
        self,
        sql: str,
        callback: Callable[..., None],
        depth: int = 0,
    ) -> None:
        """Return only result metadata for a prepared statement."""
        # DBeaver re-parses the same SQL on scroll while the previous portal
        # is still suspended. Its Describe only needs the schema; running
        # another query here would compete with the old stream. Return the
        # cached schema and let the new Execute cancel the old stream.
        if (
            self._session_query_active
            and self._active_sql == sql
            and self._active_schema is not None
        ):
            table = pa.Table.from_batches([], schema=self._active_schema)
            log.info("pg: describe uses cached schema")
            self.send_reader(self._arrow_reader(table), callback)
            return
        if _is_comment_only(sql):
            self.send_reader(_empty_reader(), callback)
            return

        # Leading comments are common in DBeaver scripts. Classify the
        # statement by its first real keyword, not by "--" / "/*".
        text = _strip_sql_comments(sql).strip().rstrip(";").strip()
        if _dml_wal_reset_call(text) is not None:
            table = pa.table(
                {
                    "status": pa.array([], type=pa.string()),
                    "archived_path": pa.array([], type=pa.string()),
                    "canceled_jobs": pa.array([], type=pa.int64()),
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
            return
        try:
            dml_spec = parse_dml(
                text,
                self.server.metadata,
                self.user,
                self.database,
                temp_tables=self._temp_tables,
            )
            if dml_spec is None and re.search(r"\$\d+", text):
                dml_spec = parse_dml(
                    re.sub(r"\$\d+", "NULL", text),
                    self.server.metadata,
                    self.user,
                    self.database,
                    temp_tables=self._temp_tables,
                )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        if dml_spec is not None:
            self.send_reader(
                self._arrow_reader(_empty_dml_result()), callback
            )
            return
        lowered = text.lower()
        first = lowered.split(None, 1)[0] if lowered else ""

        if _kill_target(sql) is not None:
            self.send_reader(_empty_reader(), callback)
            return

        info_call = _info_call(sql)
        if info_call is not None:
            try:
                table = self._info_table(*info_call)
            except Exception as exc:
                self.server.record_error()
                code, message = _split_sqlstate(_first_line(exc))
                callback(("ERROR", code, message), is_error=True)
                return
            self.send_reader(self._arrow_reader(table), callback)
            return

        # A prepared SELECT mdp_query(...) describes the inner query.
        raw_query = _query_call(sql)
        if raw_query is not None:
            if depth >= 2:
                self.send_reader(_empty_reader(), callback)
                return
            self._handle_describe(raw_query, callback, depth + 1)
            return

        try:
            if _cancel_target(sql) is not None or _is_client_setting(sql):
                self.send_reader(_empty_reader(), callback)
                return

            if is_system_query(sql):
                try:
                    table = self.server.system_query(sql, self.user)
                except RewriteError as exc:
                    self.server.record_error()
                    callback(("ERROR", exc.code, str(exc)), is_error=True)
                    return
                self.send_reader(self._arrow_reader(table), callback)
                return

            if first in ("select", "with", "values"):
                # A second DBeaver window can start Describe while the first
                # table's Flight stream is still suspended.  Running LIMIT 0
                # in that same one-query Flight session competes with the old
                # stream (and could read the old result).  Move the new query
                # to a fresh session before asking for its schema.
                if self._session_query_active:
                    self._replace_flight_session()
                # Execute the query with LIMIT 0: schema is preserved, but no
                # rows are materialized and no side effects happen.
                table = self._execute(
                    "select * from (\n"
                    f"{text}\n"
                    ") as _mdp_describe limit 0"
                )
            elif first in ("show", "describe", "explain", "summarize"):
                table = self._execute(text)
            else:
                # CREATE/DROP/INSERT/UPDATE/DELETE/SET/... have no result
                # columns; the real execution happens in the second call.
                self.send_reader(_empty_reader(), callback)
                return
        except Exception as exc:
            fallback = catalog_fallback_table(sql)
            if fallback is not None:
                log.info("pg: catalog fallback (describe): %s", exc)
                self.send_reader(self._arrow_reader(fallback), callback)
                return
            log.info("pg: describe failed: %s", exc)
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        if first in ("select", "with", "values") and not table.schema:
            # A SELECT with no RowDescription fields followed by rows is a
            # protocol violation: pgJDBC reports "resultset tuples, but no
            # field structure" and the unread stream desynchronizes the
            # connection. Fail explicitly instead of sending that frame.
            self.server.record_error()
            callback(("ERROR", "XX000", "query returned no field structure"), is_error=True)
            return

        self.send_reader(self._arrow_reader(table), callback)

    def _handle_temp_drop(self, sql: str, name: str, callback) -> None:
        try:
            reader = self._reader(sql)
        except Exception as exc:
            self.server.record_error()
            code, text = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, text), is_error=True)
            return
        self._temp_tables.discard(name)
        self.send_reader(reader, callback)

    def _handle_catalog(
        self,
        command,
        callback: Callable[..., None],
        sql: str | None = None,
    ) -> None:
        try:
            table = self.server.catalog.execute(
                command,
                self.database,
                user=self.user,
            )
        except CatalogError as exc:
            message = str(exc).lower()
            missing = "not found" in message or "does not exist" in message

            # A temporary table lives in the session database, not in the
            # catalog: let the session process handle its DROP.
            if (
                sql is not None
                and isinstance(command, Drop)
                and command.kind == "table"
                and missing
            ):
                try:
                    reader = self._reader(sql)
                except Exception as inner:
                    self.server.record_error()
                    code, text = _split_sqlstate(_first_line(inner))
                    callback(("ERROR", code, text), is_error=True)
                    return

                self.send_reader(reader, callback)
                return

            log.info("pg: catalog command failed: %s", exc)
            self.server.record_error()
            code = (
                "42501"
                if "permission denied" in str(exc).lower()
                else "XX000"
            )
            callback(("ERROR", code, str(exc)), is_error=True)
            return
        except Exception as exc:
            log.exception("pg: catalog command failed")
            self.server.record_error()
            callback(("ERROR", "XX000", _first_line(exc)), is_error=True)
            return

        reader = _empty_reader() if table is None else self._arrow_reader(table)
        self.send_reader(reader, callback)

    def handle_disconnect(
        self,
        ip: str,
        port: int,
        callback: Callable[..., None] = lambda *a, **k: None,
    ) -> None:
        if self._client is not None:
            try:
                self._client.logout()
            except Exception:
                log.exception("pg: failed to close flight session")

        if self._session_id is not None:
            log.info("pg: disconnect session=%s user=%s", self._session_id, self.user)
        unregister = getattr(self.server, "unregister_pg_connection", None)
        if unregister is not None:
            unregister(ip, port)

        self._client = None
        self._session_id = None
        return callback(True)

    # --- internals --------------------------------------------------------

    def _cancel_active_reader(self) -> None:
        """Stop a previously opened Flight stream on this session."""
        with self._active_lock:
            old = self._active_reader
            self._active_reader = None
            had_query = self._session_query_active or old is not None
            self._session_query_active = False
        if not had_query:
            log.info("pg: query switch: no previous stream")
            return
        log.info("pg: query switch: stopping previous stream")
        if old is not None:
            log.info("pg: closing previous reader")
            try:
                old.close()
            except Exception:
                pass
            log.info("pg: previous reader closed")
        session_id = self._session_id
        if session_id is not None:
            try:
                log.info("pg: calling cancel_query session=%s", session_id)
                # Call the in-process server directly. Using the same Flight
                # client that still owns the old do_get stream can deadlock the
                # cancel action (seen when DBeaver asks for max_rows=1000).
                self.server.cancel_query(session_id, self.user, notify=False)
                log.info("pg: cancel_query returned session=%s", session_id)
            except Exception:
                log.debug("pg: could not cancel previous query", exc_info=True)

    def _replace_flight_session(self) -> None:
        """Use a fresh Flight session for a repeated scroll query.

        DBeaver's scrollable result re-executes the same SQL with a larger
        max_rows while the previous portal is still suspended. Cancelling the
        old DuckDB query through the same session is timing-dependent; use an
        independent session for the new result and retire the old one
        asynchronously.
        """
        old_client = self._client
        with self._active_lock:
            old_reader = self._active_reader
            self._active_reader = None
            self._session_query_active = False
            self._active_sql = None
            self._active_schema = None
        if old_reader is not None:
            try:
                old_reader.close()
            except Exception:
                pass
        new_client = MdtpFlightClient(
            self.server.flight_client_location,
            tls_root_certs=self.server.flight_tls_root_certs,
        )
        session_id = new_client.login(
            user=self.user,
            password=self.password,
            database=self.database,
            client=self.client_addr,
        )
        with self._lock:
            self._client = new_client
            self._session_id = session_id
        log.info("pg: switched Flight session for scroll: old=%s new=%s", old_client is not None, session_id)
        if old_client is not None:
            def retire():
                try:
                    old_client.logout()
                except Exception:
                    log.debug("pg: could not retire previous Flight session", exc_info=True)
            threading.Thread(target=retire, daemon=True).start()

    def _query_reader(self, sql: str):
        """Stream a Flight result through PG without materialising it."""
        if self._session_query_active and self._active_sql == sql:
            self._replace_flight_session()
        else:
            self._cancel_active_reader()
        with self._lock:
            self._login()
            reader = self._client.query_reader(sql)
        self._active_reader = reader
        self._session_query_active = True
        schema = normalize_schema_for_pg(reader.schema)
        self._active_sql = sql
        self._active_schema = schema

        def stream_batches():
            log.info("pg: stream reader start")
            completed = False
            try:
                for chunk in reader:
                    yield normalize_batch_for_pg(chunk.data)
                completed = True
            finally:
                log.info("pg: stream reader finished completed=%s", completed)
                with self._active_lock:
                    if completed:
                        if self._active_reader is reader:
                            self._active_reader = None
                        self._session_query_active = False
                    # If the portal was replaced mid-stream, keep the reader
                    # reference: the next query must close its Flight stream
                    # before opening a new one, or get_flight_info can block.

        return aligned_stream_reader(schema, stream_batches())

    def _reader(self, sql: str):
        """
        Result as an Arrow stream for riffq.

        A table coming from Flight carries buffers that arrow-rs inside
        riffq refuses to import ("pointer ... is not aligned"). So the result
        is passed through IPC once: the reader allocates its own aligned
        buffers.
        """
        if _is_transaction_control(sql):
            return _empty_reader()

        if _is_plain_dml(sql):
            # Execute for the side effect, but do not expose DuckDB's
            # synthetic row-count result set.
            self._execute(sql)
            return _empty_reader()
        return self._query_reader(sql)

    def _arrow_reader(self, table: pa.Table):
        """Table -> Arrow stream with aligned buffers (see arrow_align)."""
        return aligned_reader(normalize_for_pg(table))

    def _login(self) -> None:
        """Open a Flight session for the connection if there is none yet."""
        if self._client is not None:
            return

        self._client = MdtpFlightClient(
            self.server.flight_client_location,
            tls_root_certs=self.server.flight_tls_root_certs,
        )

        try:
            self._session_id = self._client.login(
                user=self.user,
                password=self.password,
                database=self.database,
                client=self.client_addr,
            )
        except Exception as exc:
            # A failed login must not leave a "half-open"
            # client: the next request will try again.
            self._client = None
            self._session_id = None

            if "too many sessions" in str(exc):
                raise RuntimeError(f"53300: {exc}") from exc
            raise

        log.info(
            "pg: opened flight session %s for user=%s",
            self._session_id,
            self.user,
        )

    @staticmethod
    def _cleanup_promotion(state) -> None:
        if not state or state.get("skip"):
            return

        for key in ("temp_path", "file_path"):
            try:
                Path(state[key]).unlink(missing_ok=True)
            except (OSError, KeyError):
                pass

    def _handle_create_table_as(self, command, callback) -> None:
        state = None

        try:
            state = self.server.catalog.begin_promotion(
                command.parts,
                self.database,
                user=self.user,
                replace=command.replace,
                if_not_exists=command.if_not_exists,
            )

            if state.get("skip"):
                self.send_reader(_empty_reader(), callback)
                return

            self._login()
            rows, columns = self.server.export_session_parquet(
                self._session_id,
                command.select_sql,
                state["temp_path"],
                state["file_path"],
            )
            state["rows"] = rows
            state["columns"] = columns
            self.server.catalog.finish_promotion(state)

        except CatalogError as exc:
            self._cleanup_promotion(state)
            self.server.record_error()
            message = str(exc)
            if "permission denied" in message.lower():
                code = "42501"
            elif "already exists" in message:
                code = "42P07"
            elif "database" in message and "not found" in message:
                code = "3D000"
            elif "schema" in message and "not found" in message:
                code = "3F000"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return

        except RewriteError as exc:
            self._cleanup_promotion(state)
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return

        except Exception as exc:
            self._cleanup_promotion(state)
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        self.send_reader(_empty_reader(), callback)

    def _info_value(self, name: str):
        if name == "mdp_version":
            return __version__
        if name == "mdp_session_id":
            with self._lock:
                self._login()
                return self._session_id
        if name == "mdp_current_user":
            return self.user or ""
        if name == "mdp_current_database":
            return self.database or self.server.config.default_db_name
        if name == "mdp_current_schema":
            return "public"
        if name == "mdp_uptime_seconds":
            return float(self.server.health()["uptime_seconds"])
        if name == "mdp_catalog_version":
            return int(self.server.metadata_store.version)
        if name == "mdp_refresh_metadata":
            if not self.server.is_superuser(self.user):
                raise RewriteError(
                    "permission denied to refresh metadata",
                    "42501",
                )
            self.server.refresh_metadata()
            return int(self.server.metadata_store.version)
        if name == "mdp_is_superuser":
            return bool(self.server.is_superuser(self.user))
        raise ValueError(f"unknown mdtpdb info function: {name}")

    def _info_table(self, name: str, alias: str | None = None):
        value = self._info_value(name)
        return pa.table({(alias or name): [value]})

    def _handle_info_call(self, info_call, callback) -> None:
        try:
            table = self._info_table(*info_call)
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        self.send_reader(self._arrow_reader(table), callback)

    def _handle_pg_database(self, sql: str, callback) -> None:
        metadata = self.server.snapshot()
        table = _pg_database_table(metadata)
        connection = duckdb.connect(":memory:")
        try:
            connection.register("pg_database", table)
            # DuckDB does not allow user objects in its internal pg_catalog
            # schema; the only relation in this diagnostic query is the
            # catalog table, so dropping the qualifier is equivalent.
            query = re.sub(r"\bpg_catalog\.", "", sql, flags=re.IGNORECASE)
            result = connection.execute(query).to_arrow_table()
        finally:
            connection.close()
        self.send_reader(self._arrow_reader(result), callback)

    def _handle_raw_query(self, sql: str, callback) -> None:
        """Execute SQL in the session, bypassing the DataFusion parser."""
        if not sql.strip():
            self.server.record_error()
            callback(("ERROR", "42601", "mdp_query: SQL is empty"), is_error=True)
            return

        try:
            reader = self._reader(sql)
        except Exception as exc:
            log.info("pg: mdp_query failed: %s", exc)
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        self.send_reader(reader, callback)

    def _handle_default_privileges(self, command, callback) -> None:
        try:
            self.server.catalog.execute(
                command,
                self.database,
                user=self.user,
            )
        except CatalogError as exc:
            self.server.record_error()
            message = str(exc)
            if "permission denied" in message.lower():
                code = "42501"
            elif "does not exist" in message.lower():
                code = "42704"
            elif "not found" in message.lower():
                code = "3F000"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "status": ["ok"],
                "action": ["REVOKE" if command.revoke else "GRANT"],
                "object_kind": [command.object_kind],
                "grantees": [", ".join(command.grantees)],
            }
        )
        self.send_reader(self._arrow_reader(table), callback)

    def _handle_role_command(self, command: dict, callback) -> None:
        try:
            if command["kind"] == "create":
                result = self.server.catalog.create_role(
                    command["role"], user=self.user
                )
                table = pa.table(
                    {
                        "command": ["CREATE ROLE"],
                        "role": [result["role"]],
                        "user": [None],
                        "result": ["created"],
                    }
                )
            elif command["kind"] == "drop":
                result = self.server.catalog.drop_role(
                    command["role"],
                    if_exists=bool(command.get("if_exists")),
                    user=self.user,
                )
                table = pa.table(
                    {
                        "command": ["DROP ROLE"],
                        "role": [result["role"]],
                        "user": [None],
                        "result": [
                            "dropped" if result["dropped"] else "not_found"
                        ],
                    }
                )
            elif command["kind"] == "grant":
                result = self.server.catalog.grant_role(
                    command["role"], command["user"], user=self.user
                )
                table = pa.table(
                    {
                        "command": ["GRANT ROLE"],
                        "role": [result["role"]],
                        "user": [result["user"]],
                        "result": ["granted"],
                    }
                )
            else:
                result = self.server.catalog.revoke_role(
                    command["role"], command["user"], user=self.user
                )
                table = pa.table(
                    {
                        "command": ["REVOKE ROLE"],
                        "role": [result["role"]],
                        "user": [result["user"]],
                        "result": [
                            "revoked" if result["revoked"] else "not_member"
                        ],
                    }
                )
        except CatalogError as exc:
            self.server.record_error()
            message = str(exc)
            if "permission denied" in message.lower():
                code = "42501"
            elif "already exists" in message.lower():
                code = "42710"
            elif "does not exist" in message.lower():
                code = "42704"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)
            return

        self.send_reader(self._arrow_reader(table), callback)

    def _handle_user_command(self, command: dict, callback) -> None:
        if self.server.user_must_change_password(self.user):
            target = command.get("name", "")
            is_self_alter = (
                command["kind"] == "alter"
                and target.lower() in ("current_user", "self", (self.user or "").lower())
            )
            if not is_self_alter:
                self.server.record_error()
                callback(
                    (
                        "ERROR",
                        "28000",
                        "password change required: "
                        "ALTER USER current_user WITH PASSWORD '<new password>'",
                    ),
                    is_error=True,
                )
                return
        try:
            if command["kind"] == "create":
                if self.server.users_configured() and not self.server.is_superuser(
                    self.user
                ):
                    raise RewriteError(
                        "permission denied: CREATE USER requires a superuser",
                        "42501",
                    )
                self.server.create_user(
                    command["name"],
                    command["password"],
                    is_superuser=command["superuser"],
                )
            else:
                target = command["name"]
                if target.lower() in ("current_user", "self"):
                    target = self.user or ""
                self.server.change_password(
                    target,
                    command["password"],
                    self.user,
                )
                if target.lower() == (self.user or "").lower():
                    # The connection may not have opened a Flight session yet
                    # (first-login password change); use the new password next.
                    self.password = command["password"]
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except ValueError as exc:
            self.server.record_error()
            code = "42710" if "already exists" in str(exc) else "22023"
            callback(("ERROR", code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)
            return

        # CREATE USER / ALTER USER have no result set in PostgreSQL. Never
        # send a synthetic row table after an empty Describe: pgJDBC would
        # fail with "resultset tuples, but no field structure".
        self.send_reader(_empty_reader(), callback)

    def _handle_viewdef(self, call, callback) -> None:
        """Answer pg_get_viewdef(oid|name[, pretty]) from the live catalog."""
        argument, alias = call
        metadata = self.server.snapshot()
        view = None
        database_name = self.database or self.server.config.default_db_name
        schema_name = "public"

        if argument.isdigit():
            oid = int(argument)
            for database in (metadata.databases.values() if metadata else []):
                for schema_obj in database.schemas.values():
                    for candidate in schema_obj.views.values():
                        if candidate.oid == oid:
                            view = candidate
                            break
                    if view is not None:
                        break
                if view is not None:
                    break
        else:
            name = argument.strip()
            if "::" in name:
                name = name.split("::", 1)[0]
            name = name.strip().strip("'").replace("''", "'")
            parts = name.split(".")
            if len(parts) == 3:
                database_name, schema_name, name = parts
            elif len(parts) == 2:
                schema_name, name = parts
            database = _find(metadata.databases, database_name) if metadata else None
            schema_obj = _find(database.schemas, schema_name) if database else None
            view = _find(schema_obj.views, name) if schema_obj else None

        if view is None:
            self.server.record_error()
            callback(
                (
                    "ERROR",
                    "42704",
                    f"view definition is not available: {argument}",
                ),
                is_error=True,
            )
            return

        column = alias or "pg_get_viewdef"
        self.send_reader(
            self._arrow_reader(pa.table({column: [view.sql]})),
            callback,
        )

    def _handle_type_info(self, oid: int, callback) -> None:
        """Answer pgJDBC's pg_type lookup without sending it to DataFusion."""
        name = _PG_TYPE_NAMES.get(oid)
        if name is None:
            self.send_reader(
                self._arrow_reader(
                    pa.table(
                        {
                            "in_schema": pa.array([], type=pa.bool_()),
                            "nspname": pa.array([], type=pa.string()),
                            "typname": pa.array([], type=pa.string()),
                        }
                    )
                ),
                callback,
            )
            return
        self.send_reader(
            self._arrow_reader(
                pa.table(
                    {
                        "in_schema": [True],
                        "nspname": ["pg_catalog"],
                        "typname": [name],
                    }
                )
            ),
            callback,
        )

    def _handle_cancel(self, session_id: str, callback) -> None:
        try:
            result = self.server.cancel_query(session_id, self.user)
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "session_id": [result["session_id"]],
                "user_name": [result["user_name"]],
                "cancelled": [result["cancelled"]],
            }
        )
        self.send_reader(self._arrow_reader(table), callback)

    def _handle_kill(self, session_id: str, callback) -> None:
        try:
            result = self.server.kill_session(
                session_id,
                self.user,
                caller_session_id=self._session_id,
            )
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "session_id": [result["session_id"]],
                "user_name": [result["user_name"]],
                "killed": [result["killed"]],
            }
        )
        self.send_reader(self._arrow_reader(table), callback)

    def _handle_resource_request(self, request, callback) -> None:
        try:
            self._login()
            result = self.server.apply_session_resources(
                self._session_id,
                self.user,
                request,
            )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except ResourceLimitError as exc:
            self.server.record_error()
            callback(("ERROR", "22023", str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "memory_limit_bytes": [result["memory_limit_bytes"]],
                "threads": [result["threads"]],
                "resource_mode": [result["resource_mode"]],
                "requested_memory_bytes": [result["requested_memory_bytes"]],
                "requested_threads": [result["requested_threads"]],
            }
        )

        self.send_reader(self._arrow_reader(table), callback)

    def _execute(self, sql: str) -> pa.Table:
        with self._lock:
            self._login()
            return self._client.query(sql)


_PG_TYPE_OIDS = {
    "BOOLEAN": 16,
    "TINYINT": 21,
    "SMALLINT": 21,
    "INTEGER": 23,
    "BIGINT": 20,
    "HUGEINT": 1700,
    "UTINYINT": 21,
    "USMALLINT": 23,
    "UINTEGER": 20,
    "UBIGINT": 20,
    "REAL": 700,
    "FLOAT": 701,
    "DOUBLE": 701,
    "DECIMAL": 1700,
    "NUMERIC": 1700,
    "VARCHAR": 1043,
    "TEXT": 25,
    "BLOB": 17,
    "DATE": 1082,
    "TIME": 1083,
    "TIMESTAMP": 1114,
    "TIMESTAMPTZ": 1184,
    "INTERVAL": 1186,
    "UUID": 2950,
    "JSON": 114,
    "BIT": 1562,
}


def _pg_type_oid(data_type: str) -> int:
    name = (data_type or "").strip().upper().split("(")[0].strip()

    for suffix in (" WITH TIME ZONE", " WITHOUT TIME ZONE"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]

    return _PG_TYPE_OIDS.get(name, 25)


_PG_TYPE_NAMES = {
    16: "bool",
    20: "int8",
    21: "int2",
    23: "int4",
    25: "text",
    114: "json",
    700: "float4",
    701: "float8",
    1015: "_varchar",
    1082: "date",
    1083: "time",
    1114: "timestamp",
    1184: "timestamptz",
    1186: "interval",
    1266: "timetz",
    1562: "varbit",
    1700: "numeric",
    2950: "uuid",
}


def _type_info_oid(sql: str, query_args=None) -> int | None:
    """Recognize pgJDBC's pg_type TypeInfoCache query and return its OID."""
    lower = sql.lower()
    if "pg_catalog.pg_type" not in lower or "current_schemas" not in lower:
        return None
    if "t.oid" not in lower:
        return None
    match = re.search(r"t\.oid\s*=\s*(?:\$(\d+)|(\d+))", sql, re.IGNORECASE)
    if match is None:
        return None
    if match.group(2) is not None:
        return int(match.group(2))
    index = int(match.group(1)) - 1
    if not query_args or index >= len(query_args):
        return None
    value = query_args[index]
    if isinstance(value, int):
        return value
    if isinstance(value, bytes) and len(value) == 4:
        return int.from_bytes(value, "big")
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _find(mapping: dict, name: str):
    if name in mapping:
        return mapping[name]

    lowered = name.lower()
    for key, value in mapping.items():
        if key.lower() == lowered:
            return value
    return None


_VIEWDEF_CALL = re.compile(
    r"^\s*select\s+(?:pg_catalog\.)?pg_get_viewdef\s*\(\s*"
    r"(?P<arg>\d+|'(?:[^']|'')*'"
    r"(?:\s*::\s*(?:regclass|text|oid|varchar))?)"
    r"(?:\s*,\s*(?:true|false))?\s*\)"
    r"(?:\s+as\s+(?P<alias>[a-z_][a-z0-9_$]*))?\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _viewdef_call(sql: str):
    match = _VIEWDEF_CALL.match(sql)
    if match is None:
        return None
    return match.group("arg"), match.group("alias")


def _view_column_rows(
    metadata,
    database: str,
    schema: str,
    view,
    seen: set[int] | None = None,
):
    """Infer output columns of a catalog view from its stored SELECT.

    This covers the common DBeaver introspection paths: SELECT *, table.*,
    explicit columns, aliases and joins over catalog tables/views. Expressions
    that cannot be typed without executing the query are exposed as VARCHAR
    so clients still get the correct column list.
    """
    if seen is None:
        seen = set()
    if view.oid in seen:
        return []
    seen = set(seen)
    seen.add(view.oid)

    try:
        expression = sqlglot.parse_one(view.sql, read=MdtpDuckDB)
    except Exception:
        return []
    select = expression if isinstance(expression, exp.Select) else expression.find(exp.Select)
    if select is None:
        return []

    def relation_columns(db_name: str, schema_name: str, object_name: str):
        db = _find(metadata.databases, db_name) if metadata else None
        schema_obj = _find(db.schemas, schema_name) if db else None
        if schema_obj is None:
            return []
        table_obj = _find(schema_obj.tables, object_name)
        if table_obj is not None:
            return [
                (column.name, column.data_type, bool(column.nullable))
                for column in table_obj.columns
            ]
        view_obj = _find(schema_obj.views, object_name)
        if view_obj is not None:
            return _view_column_rows(
                metadata, db.name, schema_obj.name, view_obj, seen
            )
        return []

    sources: dict[str, list[tuple[str, str, bool]]] = {}
    ordered_sources: list[list[tuple[str, str, bool]]] = []
    for table in select.find_all(exp.Table):
        parts = [
            part.name
            for part in (
                table.args.get("catalog"),
                table.args.get("db"),
                table.this,
            )
            if part is not None
        ]
        if len(parts) == 1:
            db_name, schema_name, object_name = database, schema, parts[0]
        elif len(parts) == 2:
            db_name, schema_name, object_name = database, parts[0], parts[1]
        elif len(parts) == 3:
            db_name, schema_name, object_name = parts
        else:
            continue
        columns = relation_columns(db_name, schema_name, object_name)
        if not columns:
            continue
        alias = (table.alias_or_name or object_name).lower()
        sources[alias] = columns
        sources[object_name.lower()] = columns
        ordered_sources.append(columns)

    result: list[tuple[str, str, bool]] = []

    def add_columns(columns):
        for name, data_type, nullable in columns:
            result.append((name, data_type, nullable))

    for projection in select.expressions:
        if isinstance(projection, exp.Star):
            for columns in ordered_sources:
                add_columns(columns)
            continue
        if (
            isinstance(projection, exp.Column)
            and isinstance(projection.this, exp.Star)
        ):
            qualifier = (projection.table or "").lower()
            add_columns(sources.get(qualifier, []))
            continue

        name = projection.alias_or_name or projection.sql()
        data_type = "VARCHAR"
        nullable = True
        if isinstance(projection, exp.Column):
            qualifier = (projection.table or "").lower()
            candidates = (
                sources.get(qualifier, [])
                if qualifier
                else [column for columns in ordered_sources for column in columns]
            )
            for column_name, column_type, column_nullable in candidates:
                if column_name.lower() == (projection.name or "").lower():
                    data_type, nullable = column_type, column_nullable
                    break
        result.append((name, data_type, nullable))
    return result


_PG_DATABASE_SCHEMA = pa.schema(
    [
        ("oid", pa.int64()),
        ("datname", pa.string()),
        ("datdba", pa.int64()),
        ("encoding", pa.int64()),
        ("datcollate", pa.string()),
        ("datctype", pa.string()),
        ("datistemplate", pa.bool_()),
        ("datallowconn", pa.bool_()),
        ("datconnlimit", pa.int64()),
        ("datlastsysoid", pa.int64()),
        ("datfrozenxid", pa.int64()),
        ("datminmxid", pa.int64()),
        ("dattablespace", pa.int64()),
        ("datacl", pa.string()),
    ]
)


def _pg_database_only_query(sql: str) -> bool:
    """True for a SELECT whose only relation is pg_database.

    This is the query DBeaver uses when "Show all databases" is enabled.
    Serving it from the live snapshot avoids both unqualified pg_catalog
    resolution and riffq's cached catalog context.
    """
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return False
    if not isinstance(expression, exp.Select):
        return False
    tables = list(expression.find_all(exp.Table))
    if len(tables) != 1:
        return False
    table = tables[0]
    db = table.args.get("db")
    schema = (db.name if db is not None else "").lower()
    return (
        table.name.lower() == "pg_database"
        and schema in ("", "pg_catalog")
    )


def _pg_database_table(metadata) -> pa.Table:
    rows = []
    for database in (metadata.databases.values() if metadata else []):
        rows.append(
            {
                "oid": int(database.oid),
                "datname": database.name,
                "datdba": int(database.owner_oid or 0),
                "encoding": 6,
                "datcollate": "C",
                "datctype": "C",
                "datistemplate": False,
                "datallowconn": True,
                "datconnlimit": -1,
                "datlastsysoid": 0,
                "datfrozenxid": 0,
                "datminmxid": 0,
                "dattablespace": 1663,
                "datacl": None,
            }
        )
    return pa.Table.from_pylist(rows, schema=_PG_DATABASE_SCHEMA)


class _PgCatalogSource:
    """Live metadata source for the riffq pg_catalog/information_schema.

    One instance is created per user by riffq's per-connection catalog context.
    Without a user the source remains the bootstrap/open variant.
    """

    def __init__(self, server, user: str | None = None) -> None:
        self.server = server
        self.user = user

    def for_user(self, user: str) -> "_PgCatalogSource":
        return _PgCatalogSource(self.server, user)

    def _allowed(self, metadata, database, schema, relation) -> bool:
        if not self.user:
            return True
        try:
            PermissionChecker(metadata, self.user).check(
                ("SELECT", "INSERT", "CREATE", "DELETE", "ALL"),
                database,
                schema,
                relation,
            )
        except RewriteError:
            return False
        return True

    def databases(self, callback) -> None:
        metadata = self.server.snapshot()
        callback(
            [
                {
                    "oid": database.oid,
                    "name": database.name,
                    "datdba": database.owner_oid,
                }
                for database in (metadata.databases.values() if metadata else [])
            ]
        )

    def schemas(self, database, callback) -> None:
        metadata = self.server.snapshot()
        db = _find(metadata.databases, database) if metadata else None
        callback(
            [
                {
                    "oid": schema.oid,
                    "name": schema.name,
                    "owner_oid": schema.owner_oid,
                }
                for schema in (db.schemas.values() if db else [])
            ]
        )

    def relations(self, database, schema, callback) -> None:
        metadata = self.server.snapshot()
        db = _find(metadata.databases, database) if metadata else None
        schema_obj = _find(db.schemas, schema) if db else None

        tables = [
            table
            for table in (schema_obj.tables.values() if schema_obj else [])
            if db is not None
            and schema_obj is not None
            and self._allowed(metadata, db, schema_obj, table)
        ]
        views = [
            view
            for view in (schema_obj.views.values() if schema_obj else [])
            if db is not None
            and schema_obj is not None
            and self._allowed(metadata, db, schema_obj, view)
        ]

        rows = [
            {
                "oid": table.oid,
                "reltype_oid": table.oid + 1_000_000,
                "name": table.name,
                "kind": "table",
                "owner_oid": table.owner_oid,
                "has_index": False,
            }
            for table in tables
        ]

        rows.extend(
            {
                "oid": view.oid,
                "reltype_oid": view.oid + 1_000_000,
                "name": view.name,
                "kind": "view",
                "owner_oid": view.owner_oid,
                "has_index": False,
            }
            for view in views
        )

        callback(rows)

    def columns(self, database, schema, relation, callback) -> None:
        metadata = self.server.snapshot()
        db = _find(metadata.databases, database) if metadata else None
        schema_obj = _find(db.schemas, schema) if db else None
        table = _find(schema_obj.tables, relation) if schema_obj else None
        view = _find(schema_obj.views, relation) if schema_obj else None

        if table is not None and not self._allowed(
            metadata, db, schema_obj, table
        ):
            table = None
        if view is not None and not self._allowed(
            metadata, db, schema_obj, view
        ):
            view = None

        if table is not None:
            columns = [
                (column.name, column.data_type, bool(column.nullable))
                for column in table.columns
            ]
        elif view is not None:
            columns = _view_column_rows(
                metadata, db.name, schema_obj.name, view
            )
        else:
            columns = []

        callback(
            [
                {
                    "name": name,
                    "type_oid": _pg_type_oid(data_type),
                    "nullable": nullable,
                }
                for name, data_type, nullable in columns
            ]
        )


def _free_loopback_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


class MdtpPostgresServer:
    """PG listener on top of riffq."""

    def __init__(self, server, host: str, port: int) -> None:
        self.server = server
        self.address = f"{host}:{port}"
        self._tls_proxy = None
        self._serve_thread = None

        connection_cls = type(
            "BoundMdtpPostgresConnection",
            (MdtpPostgresConnection,),
            {"server": server},
        )

        if server.config.tls.enabled:
            backend_port = _free_loopback_port()
            backend_address = f"127.0.0.1:{backend_port}"
            self._server = riffq.RiffqServer(backend_address, connection_cls)
            self._tls_proxy = PgTlsProxy(
                host,
                port,
                "127.0.0.1",
                backend_port,
                server.config.tls.cert_file,
                server.config.tls.key_file,
                on_cancel=self._cancel_by_peer,
            )
        else:
            self._server = riffq.RiffqServer(self.address, connection_cls)

        # psql/BI clients read pg_catalog and information_schema, we serve them
        # from the live catalog rather than from the session DuckDB.
        self._server.set_lazy_catalog(_PgCatalogSource(server))

        # The forked riffq sends non-catalog user SQL straight to the host,
        # bypassing DataFusion parser/planner limitations (CTE joins, ASOF,
        # trailing comments, ...). Docker already enables it; default it on
        # for local/Windows starts too. Set MDTPDB_RIFFQ_PASSTHROUGH=0 to opt
        # out. The official wheel has no setter, so warn and continue.
        raw_passthrough = os.environ.get("MDTPDB_RIFFQ_PASSTHROUGH", "1")
        if raw_passthrough.lower() not in {"0", "false", "no", "off"}:
            setter = getattr(self._server, "set_query_passthrough", None)
            if setter is None:
                log.warning(
                    "pg: MDTPDB_RIFFQ_PASSTHROUGH is set but riffq has no "
                    "passthrough support"
                )
            else:
                setter(True)
                log.info("pg: riffq query passthrough enabled")

    def _cancel_by_peer(self, ip: str, port: int) -> bool:
        resolver = getattr(self.server, "cancel_pg_connection", None)
        if resolver is None:
            return False
        return bool(resolver(ip, port))

    def _serve_backend(self) -> None:
        try:
            self._server.start(tls=False, catalog_emulation=True)
        except Exception:
            log.exception("pg: backend listener stopped unexpectedly")

    def serve(self) -> None:
        if self._tls_proxy is not None:
            log.info("pg: TLS-only listener on %s", self.address)
            self._serve_thread = threading.Thread(
                target=self._serve_backend,
                name="mdtpdb-pg-backend",
                daemon=True,
            )
            self._serve_thread.start()
            self._tls_proxy.serve_forever()
            return

        log.info("pg: listening on %s", self.address)
        self._server.start(tls=False, catalog_emulation=True)

    def stop(self) -> None:
        if self._tls_proxy is not None:
            self._tls_proxy.stop()
