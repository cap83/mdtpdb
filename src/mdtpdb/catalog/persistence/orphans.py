# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Startup cleanup for files left behind by failed catalog/data operations.

The catalog manifest is authoritative. At server startup there are no active
readers or writers, so files in managed table folders that are not referenced
by a manifest can be removed safely, together with staging directories from
failed DML/ingestion/repartition attempts. External tables are never touched.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from mdtpdb.catalog.metadata.model import Metadata
from mdtpdb.storage.files.s3 import is_s3_uri


def _sweep_folder(folder: Path, referenced: set[str], stats: dict) -> None:
    if not folder.is_dir():
        return
    for path in list(folder.iterdir()):
        if not path.is_file():
            continue
        if path.name in referenced:
            continue
        if not (
            path.name.endswith(".parquet")
            or path.name.endswith(".tmp")
        ):
            continue
        try:
            path.unlink()
            stats["files_removed"] += 1
        except OSError:
            stats["errors"] += 1


def _remove_staging(folder: Path, stats: dict) -> None:
    if not folder.is_dir():
        return
    for child in list(folder.iterdir()):
        if not child.is_dir():
            continue
        if not (
            child.name in (
                ".dml-staging",
                ".ingest-staging",
                ".reorder-staging",
            )
            or child.name.startswith(".repartition-")
        ):
            continue
        try:
            shutil.rmtree(child)
            stats["directories_removed"] += 1
        except OSError:
            stats["errors"] += 1


def sweep_orphans(metadata: Metadata) -> dict:
    """Remove unreferenced managed files and abandoned staging directories."""
    stats = {
        "files_removed": 0,
        "directories_removed": 0,
        "errors": 0,
    }
    for database in metadata.databases.values():
        for schema in database.schemas.values():
            for table in schema.tables.values():
                base = Path(
                    table.location
                    or Path(database.location) / schema.name / table.name
                )
                if is_s3_uri(str(base)):
                    continue
                if table.partition_strategy:
                    for partition in table.partitions:
                        folder = base / (
                            partition.directory
                            or f"partitions/{partition.name}"
                        )
                        _sweep_folder(folder, set(partition.files), stats)
                    # Flat files next to partition folders are leftovers from
                    # a failed/incomplete repartition.
                    _sweep_folder(base, set(), stats)
                    _remove_staging(base, stats)
                elif table.files:
                    _sweep_folder(base, set(table.files), stats)
                    _remove_staging(base, stats)
    return stats
