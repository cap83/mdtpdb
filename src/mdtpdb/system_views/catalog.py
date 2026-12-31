# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL-visible column metadata for the ``mdp`` system views."""

from __future__ import annotations

from mdtpdb.runtime.compatibility_view import COMPATIBILITY_SCHEMA
from mdtpdb.runtime.server_view import SERVER_INFO_SCHEMA
from mdtpdb.runtime.settings_view import SETTINGS_SCHEMA
from mdtpdb.system_views.registry import SYSTEM_VIEW_SCHEMA, SYSTEM_VIEWS
from mdtpdb.system_views.replication import REPLICATION_STATUS_SCHEMA
from mdtpdb.system_views.sessions import (
    ACTIVE_QUERIES_SCHEMA,
    BACKUP_SCHEMA,
    COMPACTION_ERRORS_SCHEMA,
    COMPACTION_FILES_SCHEMA,
    COMPACTION_RUNS_SCHEMA,
    COMPACTION_STATUS_SCHEMA,
    COMPACTION_TABLES_SCHEMA,
    DATABASE_SIZES_SCHEMA,
    DEFAULT_PRIVILEGES_SCHEMA,
    DML_QUEUE_SCHEMA,
    DML_WAL_SCHEMA,
    METRICS_SCHEMA,
    PRIVILEGES_SCHEMA,
    QUERY_LOG_SCHEMA,
    QUERY_PROFILE_SCHEMA,
    QUERY_PROFILE_STAGE_SCHEMA,
    QUERY_PLAN_NODE_SCHEMA,
    RESOURCES_SCHEMA,
    ROLES_SCHEMA,
    SESSIONS_SCHEMA,
    SYSTEM_METRICS_SCHEMA,
    TABLE_PARTITIONS_SCHEMA,
    TABLE_SIZES_SCHEMA,
    USERS_SCHEMA,
)

SYSTEM_VIEW_SCHEMAS = {
    "sessions": SESSIONS_SCHEMA,
    "session_metrics": METRICS_SCHEMA,
    "resources": RESOURCES_SCHEMA,
    "backup_manifest": BACKUP_SCHEMA,
    "active_queries": ACTIVE_QUERIES_SCHEMA,
    "database_sizes": DATABASE_SIZES_SCHEMA,
    "table_sizes": TABLE_SIZES_SCHEMA,
    "system_metrics": SYSTEM_METRICS_SCHEMA,
    "privileges": PRIVILEGES_SCHEMA,
    "default_privileges": DEFAULT_PRIVILEGES_SCHEMA,
    "roles": ROLES_SCHEMA,
    "users": USERS_SCHEMA,
    "settings": SETTINGS_SCHEMA,
    "compatibility": COMPATIBILITY_SCHEMA,
    "server_info": SERVER_INFO_SCHEMA,
    "replication_status": REPLICATION_STATUS_SCHEMA,
    "system_views": SYSTEM_VIEW_SCHEMA,
    "compaction_status": COMPACTION_STATUS_SCHEMA,
    "compaction_tables": COMPACTION_TABLES_SCHEMA,
    "compaction_runs": COMPACTION_RUNS_SCHEMA,
    "compaction_errors": COMPACTION_ERRORS_SCHEMA,
    "compaction_files": COMPACTION_FILES_SCHEMA,
    "dml_queue": DML_QUEUE_SCHEMA,
    "dml_wal": DML_WAL_SCHEMA,
    "table_partitions": TABLE_PARTITIONS_SCHEMA,
    "query_log": QUERY_LOG_SCHEMA,
    "query_profiles": QUERY_PROFILE_SCHEMA,
    "query_profile_stages": QUERY_PROFILE_STAGE_SCHEMA,
    "query_profile_plan_nodes": QUERY_PLAN_NODE_SCHEMA,
    "slow_queries": QUERY_LOG_SCHEMA,
    "recent_errors": QUERY_LOG_SCHEMA,
}

# Keep the registry and the schema map in lockstep as views are added.
assert set(SYSTEM_VIEW_SCHEMAS) == {
    view.name for view in SYSTEM_VIEWS
}


def system_view_schema(name: str):
    return SYSTEM_VIEW_SCHEMAS.get(name.lower())
