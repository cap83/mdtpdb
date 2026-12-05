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

from mdtpdb.storage.s3 import is_s3_uri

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

    for database in (getattr(metadata, "databases", {}) or {}).values():
        for schema in (getattr(database, "schemas", {}) or {}).values():
            for table in (getattr(schema, "tables", {}) or {}).values():
                location = table.location
                if not location:
                    location = (
                        f"{str(database.location).rstrip('/\\')}/"
                        f"{schema.name}/{table.name}"
                    )

                files = [name for name in (table.files or []) if name]
                if files and not is_s3_uri(location):
                    folder = Path(location).resolve()
                    for name in sorted(files):
                        rows.append(
                            _file_row(
                                "managed_file",
                                folder / name,
                                database=database.name,
                                schema_name=schema.name,
                                table_name=table.name,
                                folder=str(folder.resolve()),
                                snapshot_version=snapshot_version,
                            )
                        )
                    continue

                # External table: S3 URI or an external folder. The caller
                # decides whether to copy the folder; MDTPDB never does.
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


def backup_manifest_table(rows: list[dict]) -> pa.Table:
    return pa.table(
        {
            name: [row.get(name) for row in rows]
            for name in MANIFEST_COLUMNS
        }
    )
