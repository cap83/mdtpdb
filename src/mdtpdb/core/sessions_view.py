"""
System views for session monitoring.

Users see them as regular tables in the `mdtpdb` schema:

    SELECT * FROM mdtpdb.sessions;
    SELECT * FROM mdtpdb.session_metrics;
    SELECT s.user_name, m.read_bytes
    FROM mdtpdb.sessions s JOIN mdtpdb.session_metrics m USING (session_id);

Session state lives in the parent process, so the PG frontend intercepts
queries to these tables and executes them in a separate in-memory DuckDB:
session data is registered as Arrow tables and exposed through views.
"""

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.sql.dialect import MdtpDuckDB

SESSIONS_SCHEMA = pa.schema(
    [
        ("session_id", pa.string()),
        ("user_name", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("client", pa.string()),
        ("started_at", pa.timestamp("us")),
        ("state", pa.string()),
        ("current_query", pa.string()),
        ("last_query", pa.string()),
        ("queries", pa.int64()),
        ("memory_limit_bytes", pa.int64()),
        ("threads", pa.int64()),
        ("resource_mode", pa.string()),
        ("requested_memory_bytes", pa.int64()),
        ("requested_threads", pa.int64()),
        ("current_query_started_at", pa.timestamp("us")),
    ]
)

METRICS_SCHEMA = pa.schema(
    [
        ("session_id", pa.string()),
        ("read_bytes", pa.int64()),
        ("write_bytes", pa.int64()),
        ("read_ops", pa.int64()),
        ("write_ops", pa.int64()),
    ]
)

BACKUP_SCHEMA = pa.schema(
    [
        ("kind", pa.string()),
        ("database", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("path", pa.string()),
        ("folder", pa.string()),
        ("size_bytes", pa.int64()),
        ("external", pa.bool_()),
        ("file_exists", pa.bool_()),
        ("snapshot_version", pa.int64()),
    ]
)

RESOURCES_SCHEMA = pa.schema(
    [
        ("total_memory_bytes", pa.int64()),
        ("total_memory_human", pa.string()),
        ("total_cpus", pa.int64()),
        ("max_sessions", pa.int64()),
        ("resource_shares", pa.int64()),
        ("memory_per_share_bytes", pa.int64()),
        ("memory_per_share_human", pa.string()),
        ("threads_per_share", pa.int64()),
        ("default_memory_bytes", pa.int64()),
        ("default_memory_human", pa.string()),
        ("default_threads", pa.int64()),
        ("active_sessions", pa.int64()),
        ("active_queries", pa.int64()),
    ]
)

SYSTEM_TABLES = frozenset(
    {"sessions", "session_metrics", "resources", "backup_manifest"}
)


def is_system_query(sql: str) -> bool:
    """Does the query reference mdtpdb.sessions / mdtpdb.session_metrics?"""
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return False

    for table in expression.find_all(exp.Table):
        database = table.args.get("db") or table.args.get("catalog")
        if database is None:
            continue
        if database.name.lower() != "mdtpdb":
            continue
        if table.name.lower() in SYSTEM_TABLES:
            return True

    return False


def sessions_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SESSIONS_SCHEMA)


def metrics_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=METRICS_SCHEMA)


def resources_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=RESOURCES_SCHEMA)


def backup_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=BACKUP_SCHEMA)


def is_backup_query(sql: str) -> bool:
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return False

    for table in expression.find_all(exp.Table):
        database = table.args.get("db") or table.args.get("catalog")
        if database is not None and database.name.lower() == "mdtpdb":
            if table.name.lower() == "backup_manifest":
                return True
    return False


def execute_system_query(
    sql: str,
    session_rows: list[dict],
    metric_rows: list[dict],
    resource_rows: list[dict],
    backup_rows: list[dict] | None = None,
) -> pa.Table:
    """Execute a user query against the session snapshot."""
    connection = duckdb.connect(":memory:")

    try:
        connection.register("sys_sessions", sessions_table(session_rows))
        connection.register("sys_session_metrics", metrics_table(metric_rows))
        connection.register("sys_resources", resources_table(resource_rows))
        connection.register("sys_backup_manifest", backup_table(backup_rows or []))

        connection.execute("CREATE SCHEMA IF NOT EXISTS mdtpdb")
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.sessions AS SELECT * FROM sys_sessions"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.session_metrics "
            "AS SELECT * FROM sys_session_metrics"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.resources "
            "AS SELECT * FROM sys_resources"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.backup_manifest "
            "AS SELECT * FROM sys_backup_manifest"
        )

        return connection.execute(sql).to_arrow_table()
    finally:
        connection.close()
