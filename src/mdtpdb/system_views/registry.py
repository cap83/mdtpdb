# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Discoverable registry of the ``mdp.*`` system views."""

from __future__ import annotations

from dataclasses import dataclass

import pyarrow as pa


@dataclass(frozen=True)
class SystemViewInfo:
    name: str
    description: str


SYSTEM_VIEWS: tuple[SystemViewInfo, ...] = (
    SystemViewInfo("sessions", "Sessions visible to the caller and their resource state."),
    SystemViewInfo("session_metrics", "Per-session read/write byte and operation counters."),
    SystemViewInfo("resources", "Server resource plan, limits and current load."),
    SystemViewInfo("backup_manifest", "Files and catalog objects required for a file-level backup."),
    SystemViewInfo("active_queries", "Currently running queries with progress information."),
    SystemViewInfo("database_sizes", "Per-database managed and external storage sizes."),
    SystemViewInfo("table_sizes", "Per-table storage sizes, file counts and locations."),
    SystemViewInfo("system_metrics", "Host CPU, memory and load samples."),
    SystemViewInfo("privileges", "Object privileges granted to users and roles."),
    SystemViewInfo("default_privileges", "Default privileges for future catalog objects."),
    SystemViewInfo("roles", "Roles and their user memberships."),
    SystemViewInfo("users", "Catalog users and their authentication flags."),
    SystemViewInfo("settings", "Curated non-secret server configuration and resource settings."),
    SystemViewInfo("compatibility", "PostgreSQL/Flight interface compatibility matrix."),
    SystemViewInfo("server_info", "Server version, mode, capabilities and session information."),
    SystemViewInfo("replication_status", "Catalog replication role, versions, timestamps and errors (superuser only)."),
    SystemViewInfo("system_views", "Registry of available mdp.* system views."),
    SystemViewInfo("compaction_status", "Compaction worker status and controls."),
    SystemViewInfo("compaction_tables", "Tables eligible for compaction and their state."),
    SystemViewInfo("compaction_runs", "Recent compaction runs."),
    SystemViewInfo("compaction_errors", "Recent compaction failures."),
    SystemViewInfo("compaction_files", "Files observed by the compaction worker."),
    SystemViewInfo("dml_queue", "Permanent DML queue and job state."),
    SystemViewInfo("dml_wal", "DML write-ahead log status."),
    SystemViewInfo("table_partitions", "Catalog-managed table partitions and their files."),
    SystemViewInfo("query_log", "Retained SQL query log (superuser only)."),
)


SYSTEM_VIEW_NAMES = frozenset(view.name for view in SYSTEM_VIEWS)

SYSTEM_VIEW_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("description", pa.string()),
        ("example_sql", pa.string()),
    ]
)


def system_view_rows() -> list[dict]:
    return [
        {
            "name": view.name,
            "description": view.description,
            "example_sql": f"SELECT * FROM mdp.{view.name}",
        }
        for view in SYSTEM_VIEWS
    ]
