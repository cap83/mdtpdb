# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Offline restore helpers for full metadata+snapshot backups.

The restore manifest is written next to the metadata backup by
``MdtpServer.begin_backup``. This module copies snapshot folders to their new
locations and rewrites the managed database/table locations in a copy of the
metadata catalog. It must run while the target server is stopped.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from uuid import uuid4

import duckdb

from mdtpdb.storage.files.store import fsync_directory, fsync_file


RESTORE_MANIFEST_FORMAT = 1


class RestoreError(RuntimeError):
    """A full-backup restore operation failed."""


def _absolute(path: Path | str, *, cwd: Path | None = None) -> Path:
    value = Path(path).expanduser()
    base = Path.cwd() if cwd is None else cwd
    if not value.is_absolute():
        value = base / value
    return value.resolve(strict=False)


def write_restore_manifest(path: Path | str, manifest: dict) -> Path:
    """Write a restore manifest atomically; the target must not exist."""
    target = _absolute(path)
    if target.exists() or target.is_symlink():
        raise RestoreError(f"restore manifest already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        fsync_directory(target.parent)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return target


def read_restore_manifest(path: Path | str) -> dict:
    target = _absolute(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RestoreError(
            f"cannot read restore manifest '{target}': {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise RestoreError("restore manifest must be a JSON object")
    if data.get("format") != RESTORE_MANIFEST_FORMAT:
        raise RestoreError(
            f"unsupported restore manifest format: {data.get('format')!r}"
        )
    if not isinstance(data.get("snapshots"), list):
        raise RestoreError("restore manifest has no snapshot list")
    if not data.get("metadata_path"):
        raise RestoreError("restore manifest has no metadata_path")
    return data


def parse_path_mappings(values) -> dict[Path, Path]:
    """Parse repeated ``OLD=NEW`` arguments into absolute path mappings."""
    result: dict[Path, Path] = {}
    for value in values or []:
        if "=" not in value:
            raise RestoreError(
                f"path mapping must be OLD=NEW, got {value!r}"
            )
        old, new = value.split("=", 1)
        if not old or not new:
            raise RestoreError(f"path mapping must be OLD=NEW, got {value!r}")
        old_path = _absolute(old)
        new_path = _absolute(new)
        previous = result.get(old_path)
        if previous is not None and previous != new_path:
            raise RestoreError(
                f"conflicting destination for '{old_path}': "
                f"{previous} != {new_path}"
            )
        result[old_path] = new_path
    return result


def _normalize_mappings(mapping) -> dict[Path, Path]:
    return {
        _absolute(old): _absolute(new)
        for old, new in (mapping or {}).items()
    }


def _old_cwd(manifest: dict) -> Path:
    value = manifest.get("cwd")
    if not value:
        return Path.cwd()
    return _absolute(value)


def _rewrite_one(location, mappings, old_cwd: Path, aliases=None):
    if not location:
        return None
    raw = Path(str(location)).expanduser()
    path = raw if raw.is_absolute() else old_cwd / raw
    path = path.resolve(strict=False)
    candidates = [
        (old_root, new_root)
        for old_root, new_root in mappings.items()
        if path == old_root or path.is_relative_to(old_root)
    ]
    if candidates:
        old_root, new_root = max(
            candidates,
            key=lambda item: len(item[0].parts),
        )
        return new_root / path.relative_to(old_root)

    # A backup can store a path relative to a remote working directory that
    # has no equivalent on the restore host, and symlinks can make cwd-relative
    # and resolved paths differ. The manifest records those raw source
    # locations as aliases; match them lexically as a fallback.
    for alias, new_root in sorted(
        (aliases or {}).items(),
        key=lambda item: len(Path(item[0]).parts),
        reverse=True,
    ):
        alias_path = Path(alias)
        if raw == alias_path or raw.is_relative_to(alias_path):
            return new_root / raw.relative_to(alias_path)
    return None


def _copy_snapshot_tree(source: Path, destination: Path) -> bool:
    if source == destination:
        return False
    if not source.is_dir():
        raise RestoreError(f"snapshot folder does not exist: {source}")
    if destination.exists() or destination.is_symlink():
        raise RestoreError(f"restore destination already exists: {destination}")
    if (
        destination.is_relative_to(source)
        or source.is_relative_to(destination)
    ):
        raise RestoreError(
            f"snapshot source/destination overlap: {source} / {destination}"
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(
        f".{destination.name}.{uuid4().hex}.tmp"
    )

    def copy_file(src, dst):
        shutil.copy2(src, dst)
        fsync_file(dst)

    try:
        shutil.copytree(source, temporary, copy_function=copy_file)
        fsync_directory(temporary)
        os.replace(temporary, destination)
        fsync_directory(destination.parent)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return True


def rewrite_metadata_paths(
    metadata_backup: Path | str,
    metadata_out: Path | str,
    mappings,
    *,
    old_cwd: Path | str | None = None,
    source_aliases=None,
) -> dict:
    """Rewrite managed locations in a copy of a metadata backup."""
    backup = _absolute(metadata_backup)
    output = _absolute(metadata_out)
    if backup == output:
        raise RestoreError("metadata output must differ from metadata backup")
    if output.exists() or output.is_symlink():
        raise RestoreError(f"metadata output already exists: {output}")
    if not backup.is_file():
        raise RestoreError(f"metadata backup does not exist: {backup}")

    normalized = _normalize_mappings(mappings)
    source_cwd = (
        _absolute(old_cwd) if old_cwd is not None else Path.cwd()
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.{uuid4().hex}.tmp")
    try:
        shutil.copy2(backup, temporary)
        fsync_file(temporary)
        connection = duckdb.connect(str(temporary))
        try:
            pending = connection.execute(
                "SELECT count(*) FROM catalog_move"
            ).fetchone()[0]
            if pending:
                raise RestoreError(
                    "metadata backup contains unfinished catalog moves"
                )

            database_updates = []
            for database_id, location in connection.execute(
                "SELECT id, location FROM catalog_database"
            ).fetchall():
                new_path = _rewrite_one(
                    location,
                    normalized,
                    source_cwd,
                    source_aliases,
                )
                if new_path is None:
                    if location:
                        raise RestoreError(
                            "database location is not covered by destination "
                            f"mapping: {location}"
                        )
                    continue
                database_updates.append((str(new_path), database_id))

            table_updates = []
            unmapped_tables = []
            for table_id, location in connection.execute(
                "SELECT id, location FROM catalog_table"
            ).fetchall():
                new_path = _rewrite_one(
                    location,
                    normalized,
                    source_cwd,
                    source_aliases,
                )
                if new_path is None:
                    if location:
                        unmapped_tables.append(str(location))
                    continue
                table_updates.append((str(new_path), table_id))

            connection.execute("BEGIN")
            try:
                for new_path, database_id in database_updates:
                    connection.execute(
                        "UPDATE catalog_database SET location = ? WHERE id = ?",
                        [new_path, database_id],
                    )
                for new_path, table_id in table_updates:
                    connection.execute(
                        "UPDATE catalog_table SET location = ? WHERE id = ?",
                        [new_path, table_id],
                    )
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        finally:
            connection.close()
        fsync_file(temporary)
        os.replace(temporary, output)
        fsync_directory(output.parent)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    return {
        "database_paths_changed": len(database_updates),
        "table_paths_changed": len(table_updates),
        "unmapped_table_locations": sorted(set(unmapped_tables)),
    }


def restore_backup(
    manifest_path: Path | str,
    destinations,
    metadata_out: Path | str,
    *,
    copy_snapshots: bool = True,
    snapshot_sources=None,
    metadata_backup: Path | str | None = None,
) -> dict:
    """Copy snapshots and produce restored metadata from a restore manifest."""
    manifest = read_restore_manifest(manifest_path)
    mappings = _normalize_mappings(destinations)
    snapshot_from = _normalize_mappings(snapshot_sources)

    required_sources = []
    for item in manifest["snapshots"]:
        if not isinstance(item, dict):
            raise RestoreError("snapshot entry must be an object")
        source = _absolute(item.get("source") or "")
        snapshot = _absolute(item.get("snapshot") or "")
        if not item.get("source") or not item.get("snapshot"):
            raise RestoreError("snapshot entry requires source and snapshot")
        required_sources.append((source, snapshot))
    missing = [
        str(source)
        for source, _snapshot in required_sources
        if source not in mappings
    ]
    if missing:
        raise RestoreError(
            "missing destination mapping for: " + ", ".join(missing)
        )

    alias_targets: dict[str, Path] = {}
    for item in manifest["snapshots"]:
        source = _absolute(item.get("source") or "")
        destination = mappings[source]
        for alias in item.get("source_aliases") or []:
            alias_targets[str(alias)] = destination

    source_metadata = (
        _absolute(metadata_backup)
        if metadata_backup is not None
        else _absolute(manifest["metadata_path"])
    )
    copied = []
    copied_destinations: list[Path] = []
    try:
        if copy_snapshots:
            for source, snapshot in required_sources:
                destination = mappings[source]
                local_snapshot = snapshot_from.get(snapshot, snapshot)
                did_copy = _copy_snapshot_tree(
                    local_snapshot,
                    destination,
                )
                if did_copy:
                    copied_destinations.append(destination)
                copied.append(
                    {
                        "source": str(source),
                        "snapshot": str(local_snapshot),
                        "destination": str(destination),
                        "copied": did_copy,
                    }
                )

        metadata = rewrite_metadata_paths(
            source_metadata,
            metadata_out,
            mappings,
            old_cwd=_old_cwd(manifest),
            source_aliases=alias_targets,
        )
    except Exception:
        for destination in reversed(copied_destinations):
            shutil.rmtree(destination, ignore_errors=True)
        raise
    return {
        "metadata_backup": str(source_metadata),
        "metadata_out": str(_absolute(metadata_out)),
        "snapshots": copied,
        "metadata": metadata,
    }
