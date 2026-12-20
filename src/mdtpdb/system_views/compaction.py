# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Row builders for mdp.compaction_* system views."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from mdtpdb.storage.files.s3 import is_s3_uri


def _dt(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromtimestamp(value, timezone.utc)


def _file_groups(table, folder: Path) -> list[tuple[Path, set[str]]]:
    """Table/partition folders and their manifests."""
    if getattr(table, "partition_strategy", None):
        return [
            (
                folder
                / (part.directory or f"partitions/{part.name}"),
                set(part.files or []),
            )
            for part in (getattr(table, "partitions", None) or [])
            if getattr(part, "state", "active") == "active"
        ]
    return [(folder, set(table.files or []))]


def status_row(worker) -> dict:
    status = worker.status_snapshot()
    config = status["config"]
    current = status.get("current") or {}
    return {
        "enabled": bool(config["enabled"]),
        "worker_state": status.get("state"),
        "running": status.get("state") == "running",
        "interval_seconds": config["interval_seconds"],
        "min_file_size_bytes": config["min_file_size_bytes"],
        "min_files": config["min_files"],
        "target_file_size_bytes": config["target_file_size_bytes"],
        "grace_seconds": config["grace_seconds"],
        "max_run_seconds": config.get("max_run_seconds"),
        "max_batch_seconds": config.get("max_batch_seconds"),
        "defer_if_dml_pending": config.get("defer_if_dml_pending"),
        "current_run_id": current.get("run_id"),
        "current_database": current.get("database"),
        "current_schema": current.get("schema"),
        "current_table": current.get("table"),
        "current_phase": current.get("phase"),
        "current_started_at": _dt(current.get("started_at")),
        "last_run_started_at": _dt(status.get("last_started_at")),
        "last_run_finished_at": _dt(status.get("last_finished_at")),
        "last_run_status": status.get("last_status"),
        "last_error": status.get("last_error"),
        "deferred_runs": status.get("deferred_runs", 0),
        "last_defer_reason": status.get("last_defer_reason"),
        "runs_total": status.get("runs", 0),
        "tables_compacted_total": status.get("tables_compacted", 0),
        "files_removed_total": status.get("files_removed", 0),
        "files_added_total": status.get("files_added", 0),
        "bytes_before_total": status.get("bytes_before", 0),
        "bytes_after_total": status.get("bytes_after", 0),
    }


def table_rows(metadata, worker) -> list[dict]:
    config = worker.config
    results = worker.table_results_snapshot()
    rows = []
    now = time.time()

    for database in metadata.databases.values():
        for schema in database.schemas.values():
            for table in schema.tables.values():
                location = table.location or str(
                    Path(database.location) / schema.name / table.name
                )
                if is_s3_uri(location):
                    rows.append(
                        {
                            "database_name": database.name,
                            "schema_name": schema.name,
                            "table_name": table.name,
                            "location": location,
                            "file_count": None,
                            "total_bytes": None,
                            "small_file_count": None,
                            "small_bytes": None,
                            "candidate_file_count": None,
                            "candidate_bytes": None,
                            "eligible": False,
                            "reason": "external",
                            "last_compacted_at": None,
                            "last_run_status": None,
                            "pending_gc_files": None,
                            "pending_gc_bytes": None,
                        }
                    )
                    continue

                folder = Path(location)
                files = []
                group_small_counts = []
                for group_folder, manifest in _file_groups(table, folder):
                    group_files = []
                    if group_folder.is_dir():
                        for path in group_folder.glob("*.parquet"):
                            try:
                                stat = path.stat()
                            except OSError:
                                continue
                            group_files.append(
                                (
                                    path,
                                    stat.st_size,
                                    stat.st_mtime,
                                    path.name in manifest,
                                )
                            )
                    files.extend(group_files)
                    group_small_counts.append(
                        sum(
                            1
                            for _path, size, _mtime, _manifest in group_files
                            if size < config.min_file_size_bytes
                        )
                    )

                total = sum(size for _path, size, _mtime, _manifest in files)
                small = [
                    (path, size, mtime)
                    for path, size, mtime, _manifest in files
                    if size < config.min_file_size_bytes
                ]
                candidates = [
                    (path, size, mtime)
                    for path, size, mtime, _manifest in files
                    if size < config.target_file_size_bytes
                ]
                pending = [
                    (path, size, mtime)
                    for path, size, mtime, manifest in files
                    if not manifest
                ]
                result = results.get(
                    (database.name, schema.name, table.name), {}
                )
                eligible = any(
                    count >= config.min_files
                    for count in group_small_counts
                )
                reason = "ready" if eligible else (
                    "no_files" if not files else "below_min_files"
                )
                rows.append(
                    {
                        "database_name": database.name,
                        "schema_name": schema.name,
                        "table_name": table.name,
                        "location": location,
                        "file_count": len(files),
                        "total_bytes": total,
                        "small_file_count": len(small),
                        "small_bytes": sum(size for _, size, _ in small),
                        "candidate_file_count": len(candidates),
                        "candidate_bytes": sum(size for _, size, _ in candidates),
                        "eligible": eligible,
                        "reason": reason,
                        "last_compacted_at": _dt(result.get("last_attempt_at")),
                        "last_run_status": result.get("last_status"),
                        "pending_gc_files": len(pending),
                        "pending_gc_bytes": sum(size for _, size, _ in pending),
                    }
                )
    return rows


def run_rows(worker) -> list[dict]:
    return [
        {
            **row,
            "started_at": _dt(row["started_at"]),
            "finished_at": _dt(row["finished_at"]),
        }
        for row in worker.runs_snapshot()
    ]


def error_rows(worker) -> list[dict]:
    return [
        {**row, "occurred_at": _dt(row["occurred_at"])}
        for row in worker.errors_snapshot()
    ]


def file_rows(metadata, worker) -> list[dict]:
    config = worker.config
    rows = []
    now = time.time()

    for database in metadata.databases.values():
        for schema in database.schemas.values():
            for table in schema.tables.values():
                location = table.location or str(
                    Path(database.location) / schema.name / table.name
                )
                if is_s3_uri(location):
                    continue
                folder = Path(location)
                for group_folder, manifest in _file_groups(table, folder):
                    if not group_folder.is_dir():
                        continue
                    for path in group_folder.glob("*.parquet"):
                        try:
                            stat = path.stat()
                        except OSError:
                            continue
                        in_manifest = path.name in manifest
                        eligible = (
                            None
                            if in_manifest
                            else datetime.fromtimestamp(
                                stat.st_mtime + config.grace_seconds,
                                timezone.utc,
                            )
                        )
                        rows.append(
                            {
                                "database_name": database.name,
                                "schema_name": schema.name,
                                "table_name": table.name,
                                "file_name": path.name,
                                "size_bytes": stat.st_size,
                                "state": (
                                    "manifest"
                                    if in_manifest
                                    else "pending_delete"
                                ),
                                "age_seconds": max(0.0, now - stat.st_mtime),
                                "removed_from_manifest_at": (
                                    None
                                    if in_manifest
                                    else datetime.fromtimestamp(
                                        stat.st_mtime, timezone.utc
                                    )
                                ),
                                "eligible_for_delete_at": eligible,
                                "location": str(group_folder),
                            }
                        )
    return rows
