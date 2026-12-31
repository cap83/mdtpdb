# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
System views for session monitoring.

Users see them as regular tables in the `mdp` schema:

    SELECT * FROM mdp.sessions;
    SELECT * FROM mdp.session_metrics;
    SELECT s.user_name, m.read_bytes
    FROM mdp.sessions s JOIN mdp.session_metrics m USING (session_id);

Session state lives in the parent process, so the PG frontend intercepts
queries to these tables and executes them in a separate in-memory DuckDB:
session data is registered as Arrow tables and exposed through views.
"""

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.runtime.compatibility_view import COMPATIBILITY_SCHEMA
from mdtpdb.runtime.server_view import SERVER_INFO_SCHEMA
from mdtpdb.runtime.settings_view import SETTINGS_SCHEMA
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.text import quote_string_literal
from mdtpdb.system_views.registry import SYSTEM_VIEW_SCHEMA
from mdtpdb.system_views.replication import replication_status_table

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
        ("progress_percent", pa.float64()),
        ("pid", pa.int64()),
        ("cpu_seconds", pa.float64()),
        ("memory_bytes", pa.int64()),
        ("query_read_bytes", pa.int64()),
        ("query_write_bytes", pa.int64()),
        ("query_read_ops", pa.int64()),
        ("query_write_ops", pa.int64()),
        ("locked_by", pa.string()),
        ("blocked_by", pa.string()),
        ("lock_state", pa.string()),
        ("waiting_for_client", pa.bool_()),
        ("waiting_for_client_seconds", pa.float64()),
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
        ("logical_cpus", pa.int64()),
        ("physical_cpus", pa.int64()),
        ("usable_logical_cpus", pa.int64()),
        ("usable_physical_cpus", pa.int64()),
        ("available_worker_memory_bytes", pa.int64()),
        ("available_worker_memory_human", pa.string()),
        ("available_worker_memory_source", pa.string()),
        ("max_sessions", pa.int64()),
        ("max_sessions_per_user", pa.int64()),
        ("threads_per_session", pa.int64()),
        ("threads_source", pa.string()),
        ("memory_per_session_bytes", pa.int64()),
        ("memory_per_session_human", pa.string()),
        ("memory_source", pa.string()),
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
        ("host", pa.string()),
        ("client_ip", pa.string()),
        ("client", pa.string()),
        ("query", pa.string()),
        ("started_at", pa.timestamp("us")),
        ("duration_seconds", pa.float64()),
        ("progress_percent", pa.float64()),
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
        ("locked_by", pa.string()),
        ("blocked_by", pa.string()),
        ("lock_state", pa.string()),
        ("operation_id", pa.string()),
        ("target", pa.string()),
        ("kind", pa.string()),
        ("table_name", pa.string()),
        ("waiting_for_client", pa.bool_()),
        ("waiting_for_client_seconds", pa.float64()),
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

ROLES_SCHEMA = pa.schema(
    [
        ("role_name", pa.string()),
        ("member_name", pa.string()),
    ]
)

USERS_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("oid", pa.int64()),
        ("superuser", pa.bool_()),
        ("must_change_password", pa.bool_()),
        ("password_set", pa.bool_()),
    ]
)

DML_QUEUE_SCHEMA = pa.schema(
    [
        ("operation_id", pa.string()),
        ("target", pa.string()),
        ("kind", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("user_name", pa.string()),
        ("status", pa.string()),
        ("enqueued_at", pa.timestamp("us")),
        ("started_at", pa.timestamp("us")),
        ("finished_at", pa.timestamp("us")),
        ("rows_affected", pa.int64()),
        ("error", pa.string()),
        ("error_code", pa.string()),
    ]
)

DML_WAL_SCHEMA = pa.schema(
    [
        ("wal_enabled", pa.bool_()),
        ("wal_path", pa.string()),
        ("error_count", pa.int64()),
        ("last_phase", pa.string()),
        ("last_operation_id", pa.string()),
        ("last_error", pa.string()),
        ("last_error_at", pa.timestamp("us")),
    ]
)

QUERY_LOG_SCHEMA = pa.schema(
    [
        ("started_at", pa.timestamp("us")),
        ("host", pa.string()),
        ("protocol", pa.string()),
        ("user_name", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("client_ip", pa.string()),
        ("session_id", pa.string()),
        ("status", pa.string()),
        ("sqlstate", pa.string()),
        ("duration_ms", pa.float64()),
        ("error", pa.string()),
        ("sql", pa.string()),
    ]
)

QUERY_PROFILE_SCHEMA = pa.schema(
    [
        ("profile_id", pa.string()),
        ("started_at", pa.timestamp("us")),
        ("host", pa.string()),
        ("protocol", pa.string()),
        ("user_name", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("client_ip", pa.string()),
        ("session_id", pa.string()),
        ("operation_id", pa.string()),
        ("target", pa.string()),
        ("kind", pa.string()),
        ("statement_class", pa.string()),
        ("query_hash", pa.string()),
        ("status", pa.string()),
        ("sqlstate", pa.string()),
        ("error", pa.string()),
        ("sql", pa.string()),
        ("duration_ms", pa.float64()),
        ("plan_ms", pa.float64()),
        ("execution_ms", pa.float64()),
        ("cpu_ms", pa.float64()),
        ("peak_memory_bytes", pa.int64()),
        ("spill_bytes", pa.int64()),
        ("read_bytes", pa.int64()),
        ("write_bytes", pa.int64()),
        ("rows_scanned", pa.int64()),
        ("rows_returned", pa.int64()),
        ("rows_affected", pa.int64()),
        ("bytes_returned", pa.int64()),
        ("bytes_written", pa.int64()),
        ("client_wait_ms", pa.float64()),
        ("selected_partitions", pa.list_(pa.string())),
        ("selected_files", pa.list_(pa.string())),
    ]
)

QUERY_PROFILE_STAGE_SCHEMA = pa.schema(
    [
        ("profile_id", pa.string()),
        ("stage", pa.string()),
        ("sequence", pa.int64()),
        ("duration_ms", pa.float64()),
    ]
)

QUERY_PLAN_NODE_SCHEMA = pa.schema(
    [
        ("profile_id", pa.string()),
        ("node_id", pa.string()),
        ("parent_id", pa.string()),
        ("depth", pa.int64()),
        ("operator_type", pa.string()),
        ("operator_name", pa.string()),
        ("timing_ms", pa.float64()),
        ("rows", pa.int64()),
        ("bytes", pa.int64()),
        ("rows_scanned", pa.int64()),
        ("row_groups_scanned", pa.int64()),
        ("extra_info", pa.string()),
    ]
)

TABLE_PARTITIONS_SCHEMA = pa.schema(
    [
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("partition_name", pa.string()),
        ("strategy", pa.string()),
        ("column_name", pa.string()),
        ("lower_bound", pa.string()),
        ("upper_bound", pa.string()),
        ("list_values", pa.string()),
        ("directory", pa.string()),
        ("file_count", pa.int64()),
        ("rows", pa.int64()),
        ("file_bytes", pa.int64()),
        ("state", pa.string()),
        ("partition_interval", pa.string()),
        ("partition_retention", pa.string()),
    ]
)

COMPACTION_STATUS_SCHEMA = pa.schema(
    [
        ("enabled", pa.bool_()),
        ("worker_state", pa.string()),
        ("running", pa.bool_()),
        ("interval_seconds", pa.int64()),
        ("min_file_size_bytes", pa.int64()),
        ("min_files", pa.int64()),
        ("target_file_size_bytes", pa.int64()),
        ("grace_seconds", pa.int64()),
        ("max_run_seconds", pa.int64()),
        ("max_batch_seconds", pa.int64()),
        ("defer_if_dml_pending", pa.bool_()),
        ("current_run_id", pa.string()),
        ("current_database", pa.string()),
        ("current_schema", pa.string()),
        ("current_table", pa.string()),
        ("current_phase", pa.string()),
        ("current_started_at", pa.timestamp("us")),
        ("last_run_started_at", pa.timestamp("us")),
        ("last_run_finished_at", pa.timestamp("us")),
        ("last_run_status", pa.string()),
        ("last_error", pa.string()),
        ("deferred_runs", pa.int64()),
        ("last_defer_reason", pa.string()),
        ("runs_total", pa.int64()),
        ("tables_compacted_total", pa.int64()),
        ("files_removed_total", pa.int64()),
        ("files_added_total", pa.int64()),
        ("bytes_before_total", pa.int64()),
        ("bytes_after_total", pa.int64()),
    ]
)

COMPACTION_TABLES_SCHEMA = pa.schema(
    [
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("location", pa.string()),
        ("file_count", pa.int64()),
        ("total_bytes", pa.int64()),
        ("small_file_count", pa.int64()),
        ("small_bytes", pa.int64()),
        ("candidate_file_count", pa.int64()),
        ("candidate_bytes", pa.int64()),
        ("eligible", pa.bool_()),
        ("reason", pa.string()),
        ("last_compacted_at", pa.timestamp("us")),
        ("last_run_status", pa.string()),
        ("pending_gc_files", pa.int64()),
        ("pending_gc_bytes", pa.int64()),
    ]
)

COMPACTION_RUNS_SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("trigger", pa.string()),
        ("force", pa.bool_()),
        ("started_at", pa.timestamp("us")),
        ("finished_at", pa.timestamp("us")),
        ("duration_seconds", pa.float64()),
        ("scan_ms", pa.float64()),
        ("merge_ms", pa.float64()),
        ("commit_ms", pa.float64()),
        ("status", pa.string()),
        ("tables_scanned", pa.int64()),
        ("tables_compacted", pa.int64()),
        ("tables_skipped", pa.int64()),
        ("files_before", pa.int64()),
        ("files_after", pa.int64()),
        ("bytes_before", pa.int64()),
        ("bytes_after", pa.int64()),
        ("error_count", pa.int64()),
    ]
)

COMPACTION_ERRORS_SCHEMA = pa.schema(
    [
        ("occurred_at", pa.timestamp("us")),
        ("run_id", pa.string()),
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("phase", pa.string()),
        ("error", pa.string()),
        ("error_class", pa.string()),
        ("retryable", pa.bool_()),
    ]
)

COMPACTION_FILES_SCHEMA = pa.schema(
    [
        ("database_name", pa.string()),
        ("schema_name", pa.string()),
        ("table_name", pa.string()),
        ("file_name", pa.string()),
        ("size_bytes", pa.int64()),
        ("state", pa.string()),
        ("age_seconds", pa.float64()),
        ("removed_from_manifest_at", pa.timestamp("us")),
        ("eligible_for_delete_at", pa.timestamp("us")),
        ("location", pa.string()),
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
        "roles",
        "users",
        "settings",
        "compatibility",
        "server_info",
        "replication_status",
        "system_views",
        "compaction_status",
        "compaction_tables",
        "compaction_runs",
        "compaction_errors",
        "compaction_files",
        "dml_queue",
        "dml_wal",
        "table_partitions",
        "query_log",
        "query_profiles",
        "query_profile_stages",
        "query_profile_plan_nodes",
        "slow_queries",
        "recent_errors",
    }
)


def referenced_system_tables(sql: str, *, expression=None) -> set[str]:
    """Names of mdp.* system views referenced by a SQL statement."""
    if expression is None:
        try:
            expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
        except Exception:
            return set()

    referenced = set()
    for table in expression.find_all(exp.Table):
        database = table.args.get("db") or table.args.get("catalog")
        if database is None or database.name.lower() != "mdp":
            continue
        name = table.name.lower()
        if name in SYSTEM_TABLES:
            referenced.add(name)
    return referenced


def is_system_query(sql: str, *, expression=None) -> bool:
    """Does the query reference a mdp.* system view?"""
    return bool(referenced_system_tables(sql, expression=expression))


def normalize_system_query(sql: str) -> str:
    """Drop a catalog qualifier from mdp.* names for the in-memory engine.

    DBeaver and the Flight SQL JDBC driver commonly address views as
    ``main.mdp.sessions``; system views are server-global, so the catalog part
    is not meaningful inside the isolated system-query connection.
    """
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return sql
    changed = False
    for table in expression.find_all(exp.Table):
        schema = table.args.get("db")
        catalog = table.args.get("catalog")
        if (
            catalog is not None
            and schema is not None
            and schema.name.lower() == "mdp"
        ):
            table.set("catalog", None)
            changed = True
    if not changed:
        return sql
    return expression.sql(dialect=MdtpDuckDB)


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


def dml_queue_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=DML_QUEUE_SCHEMA)


def dml_wal_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=DML_WAL_SCHEMA)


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


def roles_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=ROLES_SCHEMA)


def users_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=USERS_SCHEMA)


def settings_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SETTINGS_SCHEMA)


def compatibility_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=COMPATIBILITY_SCHEMA)


def server_info_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SERVER_INFO_SCHEMA)


def system_views_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SYSTEM_VIEW_SCHEMA)


def table_partitions_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=TABLE_PARTITIONS_SCHEMA)


def compaction_status_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=COMPACTION_STATUS_SCHEMA)


def compaction_tables_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=COMPACTION_TABLES_SCHEMA)


def compaction_runs_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=COMPACTION_RUNS_SCHEMA)


def compaction_errors_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=COMPACTION_ERRORS_SCHEMA)


def compaction_files_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=COMPACTION_FILES_SCHEMA)


def is_backup_query(sql: str) -> bool:
    try:
        expression = sqlglot.parse_one(sql, read=MdtpDuckDB)
    except Exception:
        return False

    for table in expression.find_all(exp.Table):
        database = table.args.get("db") or table.args.get("catalog")
        if database is not None and database.name.lower() == "mdp":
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
    role_rows: list[dict] | None = None,
    user_rows: list[dict] | None = None,
    settings_rows: list[dict] | None = None,
    compatibility_rows: list[dict] | None = None,
    server_info_rows: list[dict] | None = None,
    replication_status_rows: list[dict] | None = None,
    system_view_list_rows: list[dict] | None = None,
    compaction_status_rows: list[dict] | None = None,
    compaction_table_rows: list[dict] | None = None,
    compaction_run_rows: list[dict] | None = None,
    compaction_error_rows: list[dict] | None = None,
    compaction_file_rows: list[dict] | None = None,
    dml_queue_rows: list[dict] | None = None,
    dml_wal_rows: list[dict] | None = None,
    table_partition_rows: list[dict] | None = None,
    query_log_files: list[str] | None = None,
    profile_log_files: list[str] | None = None,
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
        connection.register(
            "sys_roles",
            roles_table(role_rows or []),
        )
        connection.register(
            "sys_users",
            users_table(user_rows or []),
        )
        connection.register(
            "sys_settings",
            settings_table(settings_rows or []),
        )
        connection.register(
            "sys_compatibility",
            compatibility_table(compatibility_rows or []),
        )
        connection.register(
            "sys_server_info",
            server_info_table(server_info_rows or []),
        )
        connection.register(
            "sys_replication_status",
            replication_status_table(replication_status_rows or []),
        )
        connection.register(
            "sys_system_views",
            system_views_table(system_view_list_rows or []),
        )
        connection.register(
            "sys_compaction_status",
            compaction_status_table(compaction_status_rows or []),
        )
        connection.register(
            "sys_compaction_tables",
            compaction_tables_table(compaction_table_rows or []),
        )
        connection.register(
            "sys_compaction_runs",
            compaction_runs_table(compaction_run_rows or []),
        )
        connection.register(
            "sys_compaction_errors",
            compaction_errors_table(compaction_error_rows or []),
        )
        connection.register(
            "sys_compaction_files",
            compaction_files_table(compaction_file_rows or []),
        )
        connection.register(
            "sys_dml_queue", dml_queue_table(dml_queue_rows or [])
        )
        connection.register(
            "sys_dml_wal", dml_wal_table(dml_wal_rows or [])
        )
        connection.register(
            "sys_table_partitions",
            table_partitions_table(table_partition_rows or []),
        )
        if query_log_files:
            files = ", ".join(
                quote_string_literal(str(path))
                for path in query_log_files
            )
            connection.execute(
                "CREATE OR REPLACE VIEW sys_query_log AS "
                f"SELECT * FROM read_json_auto([{files}], "
                "union_by_name = true)"
            )
        else:
            connection.register(
                "sys_query_log",
                pa.Table.from_pylist([], schema=QUERY_LOG_SCHEMA),
            )
        if profile_log_files:
            files = ", ".join(
                quote_string_literal(str(path))
                for path in profile_log_files
            )
            raw = f"read_json_auto([{files}], union_by_name = true)"
            connection.execute(
                "CREATE OR REPLACE VIEW sys_query_profiles AS "
                "SELECT profile_id, CAST(started_at AS TIMESTAMP) AS started_at, "
                "host, protocol, user_name, database_name, schema_name, "
                "client_ip, session_id, operation_id, target, kind, "
                "statement_class, "
                "query_hash, status, sqlstate, error, sql, "
                "CAST(duration_ms AS DOUBLE) AS duration_ms, "
                "CAST(plan_ms AS DOUBLE) AS plan_ms, "
                "CAST(execution_ms AS DOUBLE) AS execution_ms, "
                "CAST(cpu_ms AS DOUBLE) AS cpu_ms, "
                "CAST(peak_memory_bytes AS BIGINT) AS peak_memory_bytes, "
                "CAST(spill_bytes AS BIGINT) AS spill_bytes, "
                "CAST(read_bytes AS BIGINT) AS read_bytes, "
                "CAST(write_bytes AS BIGINT) AS write_bytes, "
                "CAST(rows_scanned AS BIGINT) AS rows_scanned, "
                "CAST(rows_returned AS BIGINT) AS rows_returned, "
                "CAST(rows_affected AS BIGINT) AS rows_affected, "
                "CAST(bytes_returned AS BIGINT) AS bytes_returned, "
                "CAST(bytes_written AS BIGINT) AS bytes_written, "
                "CAST(client_wait_ms AS DOUBLE) AS client_wait_ms, "
                "selected_partitions, selected_files "
                f"FROM {raw} WHERE record_type = 'query'"
            )
            connection.execute(
                "CREATE OR REPLACE VIEW sys_query_profile_stages AS "
                "SELECT profile_id, stage.stage AS stage, "
                "CAST(stage.sequence AS BIGINT) AS sequence, "
                "CAST(stage.duration_ms AS DOUBLE) AS duration_ms "
                "FROM (SELECT profile_id, UNNEST(stages) AS stage "
                f"FROM {raw} WHERE record_type = 'query')"
            )
            connection.execute(
                "CREATE OR REPLACE VIEW sys_query_profile_plan_nodes AS "
                "SELECT profile_id, node.node_id AS node_id, "
                "node.parent_id AS parent_id, "
                "CAST(node.depth AS BIGINT) AS depth, "
                "node.operator_type AS operator_type, "
                "node.operator_name AS operator_name, "
                "CAST(node.timing_ms AS DOUBLE) AS timing_ms, "
                "CAST(node.rows AS BIGINT) AS rows, "
                "CAST(node.bytes AS BIGINT) AS bytes, "
                "CAST(node.rows_scanned AS BIGINT) AS rows_scanned, "
                "CAST(node.row_groups_scanned AS BIGINT) AS row_groups_scanned, "
                "node.extra_info AS extra_info "
                "FROM (SELECT profile_id, UNNEST(plan_nodes) AS node "
                f"FROM {raw} WHERE record_type = 'query')"
            )
        else:
            connection.register(
                "sys_query_profiles",
                pa.Table.from_pylist([], schema=QUERY_PROFILE_SCHEMA),
            )
            connection.register(
                "sys_query_profile_stages",
                pa.Table.from_pylist([], schema=QUERY_PROFILE_STAGE_SCHEMA),
            )
            connection.register(
                "sys_query_profile_plan_nodes",
                pa.Table.from_pylist([], schema=QUERY_PLAN_NODE_SCHEMA),
            )

        connection.execute("CREATE SCHEMA IF NOT EXISTS mdp")
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.sessions AS SELECT * FROM sys_sessions"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.session_metrics "
            "AS SELECT * FROM sys_session_metrics"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.resources "
            "AS SELECT * FROM sys_resources"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.backup_manifest "
            "AS SELECT * FROM sys_backup_manifest"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.active_queries "
            "AS SELECT * FROM sys_active_queries"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.database_sizes "
            "AS SELECT * FROM sys_database_sizes"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.table_sizes "
            "AS SELECT * FROM sys_table_sizes"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.system_metrics "
            "AS SELECT * FROM sys_system_metrics"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.privileges "
            "AS SELECT * FROM sys_privileges"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.default_privileges "
            "AS SELECT * FROM sys_default_privileges"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.roles "
            "AS SELECT * FROM sys_roles"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.users "
            "AS SELECT * FROM sys_users"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.settings "
            "AS SELECT * FROM sys_settings"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.compatibility "
            "AS SELECT * FROM sys_compatibility"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.server_info "
            "AS SELECT * FROM sys_server_info"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.replication_status "
            "AS SELECT * FROM sys_replication_status"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.system_views "
            "AS SELECT * FROM sys_system_views"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.compaction_status "
            "AS SELECT * FROM sys_compaction_status"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.compaction_tables "
            "AS SELECT * FROM sys_compaction_tables"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.compaction_runs "
            "AS SELECT * FROM sys_compaction_runs"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.compaction_errors "
            "AS SELECT * FROM sys_compaction_errors"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.compaction_files "
            "AS SELECT * FROM sys_compaction_files"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.dml_queue "
            "AS SELECT * FROM sys_dml_queue"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.dml_wal "
            "AS SELECT * FROM sys_dml_wal"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.table_partitions "
            "AS SELECT * FROM sys_table_partitions"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.query_log "
            "AS SELECT * FROM sys_query_log"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.query_profiles "
            "AS SELECT * FROM sys_query_profiles"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.query_profile_stages "
            "AS SELECT * FROM sys_query_profile_stages"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.query_profile_plan_nodes "
            "AS SELECT * FROM sys_query_profile_plan_nodes"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.slow_queries AS "
            "SELECT * FROM sys_query_log "
            "ORDER BY duration_ms DESC LIMIT 100"
        )
        connection.execute(
            "CREATE OR REPLACE VIEW mdp.recent_errors AS "
            "SELECT * FROM sys_query_log "
            "WHERE status IN ('error', 'canceled') "
            "ORDER BY started_at DESC LIMIT 100"
        )

        return connection.sql(
            normalize_system_query(sql)
        ).to_arrow_table()
    finally:
        connection.close()
