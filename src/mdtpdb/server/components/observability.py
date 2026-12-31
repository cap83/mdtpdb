# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server health, backup manifests/metadata and system-query assembly."""

from __future__ import annotations

import time

from mdtpdb import __version__
from mdtpdb.storage.backup import backup_manifest_table, build_backup_manifest
from mdtpdb.runtime.compatibility import compatibility_matrix
from mdtpdb.system_views.compaction import (
    error_rows as compaction_error_rows,
    file_rows as compaction_file_rows,
    run_rows as compaction_run_rows,
    status_row as compaction_status_row,
    table_rows as compaction_table_rows,
)
from mdtpdb.system_views.sessions import (
    execute_system_query,
    is_backup_query,
    referenced_system_tables,
)
from mdtpdb.runtime.compatibility_view import COMPATIBILITY_ROWS
from mdtpdb.runtime.query_log import query_log_files
from mdtpdb.runtime.query_profile import query_profile_files
from mdtpdb.runtime.server_view import server_info_row
from mdtpdb.runtime.settings_view import setting_rows
from mdtpdb.system_views.registry import system_view_rows
from mdtpdb.system_views.system import (
    default_privilege_rows,
    partition_rows,
    privilege_rows,
    role_rows,
    storage_rows,
    user_rows,
)
from mdtpdb.sql.rewrite import RewriteError


class ServerObservabilityMixin:
    """Server mixin for health, backups and mdp.* system queries."""

    def health(self) -> dict:
        with self._stats_lock:
            started_at = self.stats["started_at"]
            queries = self.stats["queries"]
            errors = self.stats["errors"]

        manager = getattr(self, "session_manager", None) or getattr(
            self,
            "flight_server",
            None,
        )
        sessions = len(manager.workers) if manager is not None else 0

        compaction = (
            self.compaction.stats_snapshot()
            if getattr(self, "compaction", None) is not None
            else {}
        )

        return {
            "status": "ok",
            "version": __version__,
            "uptime_seconds": round(time.time() - started_at, 3),
            "sessions": sessions,
            "catalog_snapshot": self.metadata_store.version,
            "databases": len(self.metadata.databases) if self.metadata else 0,
            "queries": queries,
            "errors": errors,
            "compaction": compaction,
            "resources": self.resources_snapshot(),
            "formats": compatibility_matrix(),
        }

    def backup_manifest_rows(self) -> list[dict]:
        with self._lock:
            metadata = self.metadata
            version = self.metadata_store.version

        return build_backup_manifest(
            self.config.metadata_db,
            metadata,
            version,
        )

    def backup_manifest(self):
        """Files needed for a file-level backup of the catalog and tables."""
        return backup_manifest_table(self.backup_manifest_rows())

    def backup_metadata(
        self,
        path: str,
        user: str | None = None,
        database: str | None = None,
    ) -> dict:
        """Create a standalone metadata-only DuckDB catalog backup.

        The catalog is copied while holding the catalog lock, so users,
        roles, grants and table metadata are consistent. Parquet data and
        external objects are not included.
        """
        self.assert_writable("metadata backup")
        if self.users_configured() and not self.is_superuser(user):
            raise PermissionError("backup_metadata requires a superuser")

        target = str(path or "").strip()
        if not target:
            raise ValueError("backup_metadata: 'path' is required")

        result = self.catalog.backup_metadata(
            target,
            metadata_db=self.config.metadata_db,
            database=database,
        )
        result.setdefault("snapshot_version", self.metadata_store.version)
        return result

    def system_query(self, sql: str, user: str | None = None):
        """Query against the mdp.* system tables."""
        backup_rows = []
        if is_backup_query(sql):
            if not self.is_superuser(user):
                raise RewriteError(
                    "backup manifest requires superuser", "42501"
                )
            backup_rows = self.backup_manifest_rows()

        referenced = referenced_system_tables(sql)
        privileged = referenced & {
            "database_sizes",
            "table_sizes",
            "system_metrics",
            "privileges",
            "default_privileges",
            "roles",
            "users",
            "settings",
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
            "replication_status",
        }
        if privileged and not self.is_superuser(user):
            raise RewriteError(
                "system storage and privilege views require superuser", "42501"
            )

        sessions, metrics = self.sessions_snapshot(user)
        active_rows = (
            self.active_queries_snapshot(user)
            if "active_queries" in referenced
            else []
        )
        storage_database_rows = []
        storage_table_rows = []
        if referenced & {"database_sizes", "table_sizes"}:
            storage_database_rows, storage_table_rows = storage_rows(
                self.metadata, self.metadata_store.version
            )
        compaction_status_rows = (
            [compaction_status_row(self.compaction)]
            if "compaction_status" in referenced and self.compaction
            else []
        )
        compaction_tables_data = (
            compaction_table_rows(self.metadata, self.compaction)
            if "compaction_tables" in referenced and self.compaction
            else []
        )
        compaction_runs_data = (
            compaction_run_rows(self.compaction)
            if "compaction_runs" in referenced and self.compaction
            else []
        )
        compaction_errors_data = (
            compaction_error_rows(self.compaction)
            if "compaction_errors" in referenced and self.compaction
            else []
        )
        compaction_files_data = (
            compaction_file_rows(self.metadata, self.compaction)
            if "compaction_files" in referenced and self.compaction
            else []
        )
        dml_queue_data = (
            self.dml_queue.snapshot()
            if "dml_queue" in referenced and getattr(self, "dml_queue", None)
            else []
        )
        dml_wal_data = (
            [self.dml_queue.wal_status()]
            if "dml_wal" in referenced and getattr(self, "dml_queue", None)
            else []
        )
        table_partition_data = (
            partition_rows(self.metadata)
            if "table_partitions" in referenced
            else []
        )
        query_log_file_paths = (
            [
                str(path)
                for path in query_log_files(
                    self.config.query_log.directory
                )
            ]
            if referenced & {"query_log", "slow_queries", "recent_errors"}
            else []
        )
        profile_log_file_paths = (
            [
                str(path)
                for path in query_profile_files(
                    getattr(
                        getattr(self.config, "profiling", None),
                        "directory",
                        self.config.query_log.directory,
                    )
                )
            ]
            if referenced
            & {
                "query_profiles",
                "query_profile_stages",
                "query_profile_plan_nodes",
            }
            else []
        )
        settings_data = (
            setting_rows(self.config) if "settings" in referenced else []
        )
        compatibility_data = (
            list(COMPATIBILITY_ROWS)
            if "compatibility" in referenced
            else []
        )
        server_info_data = (
            [server_info_row(self)] if "server_info" in referenced else []
        )
        replication_status_data = (
            [self.replication_status()]
            if "replication_status" in referenced
            else []
        )
        system_view_list_data = (
            system_view_rows() if "system_views" in referenced else []
        )
        return execute_system_query(
            sql,
            sessions,
            metrics,
            [self.resources_snapshot()],
            backup_rows,
            active_query_rows=active_rows,
            database_size_rows=storage_database_rows,
            table_size_rows=storage_table_rows,
            system_metric_rows=[self.system_metrics_snapshot()]
            if "system_metrics" in referenced
            else [],
            privilege_rows=(
                privilege_rows(self.metadata) if "privileges" in referenced else []
            ),
            default_privilege_rows=(
                default_privilege_rows(self.metadata)
                if "default_privileges" in referenced
                else []
            ),
            role_rows=(
                role_rows(self.metadata) if "roles" in referenced else []
            ),
            user_rows=(
                user_rows(self.metadata) if "users" in referenced else []
            ),
            settings_rows=settings_data,
            compatibility_rows=compatibility_data,
            server_info_rows=server_info_data,
            replication_status_rows=replication_status_data,
            system_view_list_rows=system_view_list_data,
            compaction_status_rows=compaction_status_rows,
            compaction_table_rows=compaction_tables_data,
            compaction_run_rows=compaction_runs_data,
            compaction_error_rows=compaction_errors_data,
            compaction_file_rows=compaction_files_data,
            dml_queue_rows=dml_queue_data,
            dml_wal_rows=dml_wal_data,
            table_partition_rows=table_partition_data,
            query_log_files=query_log_file_paths,
            profile_log_files=profile_log_file_paths,
        )
