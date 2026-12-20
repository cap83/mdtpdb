# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""File-level backup manifest.

MDTPDB is analytical: source data is normally rebuildable upstream. This module
exposes the minimum file set needed for a consistent point-in-time copy:

- the DuckDB catalog file (and its WAL, if present);
- every managed parquet file referenced by the catalog;
- external local folders as an opaque path;
- S3 external tables as a URI (never copied by MDTPDB).

The manifest is read-only and does not copy anything. A caller quiesces writes
or retries when ``snapshot_version`` changes during the copy.
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa

from mdtpdb.storage.files.s3 import is_s3_uri

MANIFEST_COLUMNS = (
    "kind",
    "database",
    "schema_name",
    "table_name",
    "path",
    "folder",
    "size_bytes",
    "external",
    "file_exists",
    "snapshot_version",
)


def _file_row(
    kind: str,
    path: Path,
    *,
    database: str = "",
    schema_name: str = "",
    table_name: str = "",
    folder: str = "",
    external: bool = False,
    snapshot_version: int = 0,
) -> dict:
    exists = path.is_file()
    size = path.stat().st_size if exists else 0
    return {
        "kind": kind,
        "database": database,
        "schema_name": schema_name,
        "table_name": table_name,
        "path": str(path),
        "folder": folder or str(path.parent),
        "size_bytes": size,
        "external": bool(external),
        "file_exists": bool(exists),
        "snapshot_version": int(snapshot_version),
    }


def build_backup_manifest(
    metadata_db: str,
    metadata,
    snapshot_version: int,
) -> list[dict]:
    rows: list[dict] = []

    catalog = Path(metadata_db)
    if str(metadata_db) != ":memory:":
        rows.append(
            _file_row(
                "catalog",
                catalog.resolve(),
                snapshot_version=snapshot_version,
            )
        )
        wal = Path(f"{catalog}.wal")
        if wal.exists():
            rows.append(
                _file_row(
                    "catalog_wal",
                    wal.resolve(),
                    snapshot_version=snapshot_version,
                )
            )
        dml_wal = catalog.parent / "dml.wal"
        if dml_wal.exists():
            rows.append(
                _file_row(
                    "dml_wal",
                    dml_wal.resolve(),
                    snapshot_version=snapshot_version,
                )
            )

    for database in (getattr(metadata, "databases", {}) or {}).values():
        for schema in (getattr(database, "schemas", {}) or {}).values():
            for table in (getattr(schema, "tables", {}) or {}).values():
                location = table.location
                if not location:
                    location = (
                        f"{str(database.location).rstrip('/\\')}/"
                        f"{schema.name}/{table.name}"
                    )

                if is_s3_uri(location):
                    # External S3 table: URI only.
                    rows.append(
                        {
                            "kind": "external_table",
                            "database": database.name,
                            "schema_name": schema.name,
                            "table_name": table.name,
                            "path": str(location),
                            "folder": str(location),
                            "size_bytes": 0,
                            "external": True,
                            "file_exists": None,
                            "snapshot_version": int(snapshot_version),
                        }
                    )
                    continue

                base = Path(location).resolve()
                files = [name for name in (table.files or []) if name]
                managed: list[tuple[Path, str]] = [
                    (base / name, str(base)) for name in sorted(files)
                ]
                for partition in getattr(table, "partitions", None) or []:
                    folder = (
                        base / (partition.directory or f"partitions/{partition.name}")
                    ).resolve()
                    for name in sorted(partition.files or []):
                        if name:
                            managed.append((folder / name, str(folder)))
                if managed:
                    for path, folder in managed:
                        rows.append(
                            _file_row(
                                "managed_file",
                                path,
                                database=database.name,
                                schema_name=schema.name,
                                table_name=table.name,
                                folder=folder,
                                snapshot_version=snapshot_version,
                            )
                        )
                    continue

                # External table: a ready folder not owned by the manifest.
                # The caller decides whether to copy the folder; MDTPDB
                # never copies external data.
                rows.append(
                    {
                        "kind": "external_table",
                        "database": database.name,
                        "schema_name": schema.name,
                        "table_name": table.name,
                        "path": str(location),
                        "folder": str(location),
                        "size_bytes": 0,
                        "external": True,
                        "file_exists": None,
                        "snapshot_version": int(snapshot_version),
                    }
                )

    return rows


def backup_manifest_issues(
    rows: list[dict],
    *,
    expected_version: int | None = None,
) -> list[str]:
    """Return human-readable consistency problems in a backup manifest."""
    issues: list[str] = []
    for row in rows:
        if row.get("kind") == "external_table":
            continue
        path = row.get("path")
        if row.get("kind") != "catalog_wal" and not row.get("file_exists"):
            issues.append(f"missing file: {path}")
        if (
            expected_version is not None
            and int(row.get("snapshot_version") or 0) != int(expected_version)
        ):
            issues.append(
                f"snapshot version mismatch for {path}: "
                f"{row.get('snapshot_version')} != {expected_version}"
            )
    return issues


def backup_manifest_table(rows: list[dict]) -> pa.Table:
    return pa.table(
        {
            name: [row.get(name) for row in rows]
            for name in MANIFEST_COLUMNS
        }
    )
