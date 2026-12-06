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
        ("pid", pa.int64()),
        ("cpu_seconds", pa.float64()),
        ("memory_bytes", pa.int64()),
        ("query_read_bytes", pa.int64()),
        ("query_write_bytes", pa.int64()),
        ("query_read_ops", pa.int64()),
        ("query_write_ops", pa.int64()),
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

ACTIVE_QUERIES_SCHEMA = pa.schema(
    [
        ("session_id", pa.string()),
        ("user_name", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("client", pa.string()),
        ("query", pa.string()),
        ("started_at", pa.timestamp("us")),
        ("duration_seconds", pa.float64()),
        ("cpu_seconds", pa.float64()),
        ("cpu_percent", pa.float64()),
        ("memory_bytes", pa.int64()),
        ("read_bytes", pa.int64()),
        ("write_bytes", pa.int64()),
        ("read_ops", pa.int64()),
        ("write_ops", pa.int64()),
        ("threads", pa.int64()),
        ("memory_limit_bytes", pa.int64()),
        ("pid", pa.int64()),
        ("state", pa.string()),
    ]
)

DATABASE_SIZES_SCHEMA = pa.schema(
    [
        ("database_name", pa.string()),
        ("location", pa.string()),
        ("size_bytes", pa.int64()),
        ("size_human", pa.string()),
        ("managed_bytes", pa.int64()),
        ("external_bytes", pa.int64()),
        ("table_count", pa.int64()),
        ("file_count", pa.int64()),
        ("snapshot_version", pa.int64()),
    ]
)

TABLE_SIZES_SCHEMA = pa.schema(
    [
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("object_type", pa.string()),
        ("external", pa.bool_()),
        ("size_bytes", pa.int64()),
        ("size_human", pa.string()),
        ("file_count", pa.int64()),
        ("last_modified", pa.timestamp("us")),
        ("location", pa.string()),
    ]
)

SYSTEM_METRICS_SCHEMA = pa.schema(
    [
        ("sampled_at", pa.timestamp("us")),
        ("sample_interval_seconds", pa.float64()),
        ("cpu_percent", pa.float64()),
        ("load_avg_1m", pa.float64()),
        ("memory_total_bytes", pa.int64()),
        ("memory_used_bytes", pa.int64()),
        ("memory_available_bytes", pa.int64()),
        ("disk_read_bytes_per_sec", pa.float64()),
        ("disk_write_bytes_per_sec", pa.float64()),
        ("disk_read_ops_per_sec", pa.float64()),
        ("disk_write_ops_per_sec", pa.float64()),
        ("disk_read_latency_ms", pa.float64()),
        ("disk_write_latency_ms", pa.float64()),
        ("network_rx_bytes_per_sec", pa.float64()),
        ("network_tx_bytes_per_sec", pa.float64()),
        ("network_rx_packets_per_sec", pa.float64()),
        ("network_tx_packets_per_sec", pa.float64()),
        ("active_sessions", pa.int64()),
        ("active_queries", pa.int64()),
    ]
)

PRIVILEGES_SCHEMA = pa.schema(
    [
        ("grantee", pa.string()),
        ("grantee_type", pa.string()),
        ("grantor", pa.string()),
        ("privilege", pa.string()),
        ("object_type", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("object_name", pa.string()),
        ("object_owner", pa.string()),
        ("grantable", pa.bool_()),
    ]
)

DEFAULT_PRIVILEGES_SCHEMA = pa.schema(
    [
        ("owner_name", pa.string()),
        ("object_type", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("grantee", pa.string()),
        ("grantee_type", pa.string()),
        ("privilege", pa.string()),
        ("grantable", pa.bool_()),
    ]
)

SYSTEM_TABLES = frozenset(
    {
        "sessions",
        "session_metrics",
        "resources",
        "backup_manifest",
        "active_queries",
        "database_sizes",
        "table_sizes",
        "system_metrics",
        "privileges",
        "default_privileges",
    }
)


def referenced_system_tables(sql: str) -> set[str]:
    """Names of mdtpdb.* system views referenced by a SQL statement."""
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return set()

    referenced = set()
    for table in expression.find_all(exp.Table):
        database = table.args.get("db") or table.args.get("catalog")
        if database is None or database.name.lower() != "mdtpdb":
            continue
        name = table.name.lower()
        if name in SYSTEM_TABLES:
            referenced.add(name)
    return referenced


def is_system_query(sql: str) -> bool:
    """Does the query reference a mdtpdb.* system view?"""
    return bool(referenced_system_tables(sql))


def sessions_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SESSIONS_SCHEMA)


def metrics_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=METRICS_SCHEMA)


def resources_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=RESOURCES_SCHEMA)


def backup_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=BACKUP_SCHEMA)


def active_queries_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=ACTIVE_QUERIES_SCHEMA)


def database_sizes_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=DATABASE_SIZES_SCHEMA)


def table_sizes_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=TABLE_SIZES_SCHEMA)


def system_metrics_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SYSTEM_METRICS_SCHEMA)


def privileges_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=PRIVILEGES_SCHEMA)


def default_privileges_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=DEFAULT_PRIVILEGES_SCHEMA)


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
    active_query_rows: list[dict] | None = None,
    database_size_rows: list[dict] | None = None,
    table_size_rows: list[dict] | None = None,
    system_metric_rows: list[dict] | None = None,
    privilege_rows: list[dict] | None = None,
    default_privilege_rows: list[dict] | None = None,
) -> pa.Table:
    """Execute a user query against the session snapshot."""
    connection = duckdb.connect(":memory:")

    try:
        connection.register("sys_sessions", sessions_table(session_rows))
        connection.register("sys_session_metrics", metrics_table(metric_rows))
        connection.register("sys_resources", resources_table(resource_rows))
        connection.register("sys_backup_manifest", backup_table(backup_rows or []))
        connection.register(
            "sys_active_queries", active_queries_table(active_query_rows or [])
        )
        connection.register(
            "sys_database_sizes", database_sizes_table(database_size_rows or [])
        )
        connection.register(
            "sys_table_sizes", table_sizes_table(table_size_rows or [])
        )
        connection.register(
            "sys_system_metrics", system_metrics_table(system_metric_rows or [])
        )
        connection.register(
            "sys_privileges", privileges_table(privilege_rows or [])
        )
        connection.register(
            "sys_default_privileges",
            default_privileges_table(default_privilege_rows or []),
        )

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
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.active_queries "
            "AS SELECT * FROM sys_active_queries"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.database_sizes "
            "AS SELECT * FROM sys_database_sizes"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.table_sizes "
            "AS SELECT * FROM sys_table_sizes"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.system_metrics "
            "AS SELECT * FROM sys_system_metrics"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.privileges "
            "AS SELECT * FROM sys_privileges"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdtpdb.default_privileges "
            "AS SELECT * FROM sys_default_privileges"
        )

        return connection.execute(sql).to_arrow_table()
    finally:
        connection.close()
