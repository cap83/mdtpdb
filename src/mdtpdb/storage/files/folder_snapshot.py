# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Create a hardlink snapshot of one local folder.

The snapshot is a sibling directory tree whose files are hardlinks to the
source files. It is intended for MDTPDB managed Parquet files: published files
are immutable and replaced atomically, so a hardlink snapshot freezes the file
set without copying the file contents.

A hardlink shares the inode with its source. If a source file is modified in
place, the snapshot observes the modification too. Callers that use this helper
for live data must coordinate with writers or only snapshot immutable files.
The helper does not acquire catalog/reader leases and does not integrate with
the DML scheduler; those are later layers.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from mdtpdb.storage.files.store import fsync_directory


class FolderSnapshotError(RuntimeError):
    """A folder couldn't be snapshotted."""


@dataclass(frozen=True)
class FolderSnapshot:
    """Result of taking one folder snapshot."""

    snapshot_id: str
    source: Path
    target: Path
    files: int
    directories: int
    size_bytes: int
    created_at: str
    mode: str = "hardlink"

    def to_dict(self) -> dict[str, object]:
        return {
            "snapshot_id": self.snapshot_id,
            "source": str(self.source),
            "target": str(self.target),
            "files": self.files,
            "directories": self.directories,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at,
            "mode": self.mode,
        }


def _snapshot_id() -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{uuid4().hex[:8]}"


def _absolute(path: Path | str) -> Path:
    value = Path(path).expanduser()
    if not value.is_absolute():
        value = Path.cwd() / value
    return value.resolve(strict=False)


def _validate_paths(source: Path, target: Path) -> None:
    if not source.is_dir():
        if source.exists():
            raise FolderSnapshotError(f"snapshot source is not a directory: {source}")
        raise FolderSnapshotError(f"snapshot source does not exist: {source}")

    if target.exists() or target.is_symlink():
        raise FolderSnapshotError(f"snapshot target already exists: {target}")

    if target == source:
        raise FolderSnapshotError("snapshot source and target must differ")
    if target.is_relative_to(source):
        raise FolderSnapshotError(
            f"snapshot target must not be inside the source: {target}"
        )
    if source.is_relative_to(target):
        raise FolderSnapshotError(
            f"snapshot source must not be inside the target: {source}"
        )


def _clone_tree(
    source: Path,
    target: Path,
    *,
    skip_hidden: bool = False,
) -> tuple[int, int, int]:
    files = 0
    directories = 0
    size_bytes = 0

    with os.scandir(source) as entries:
        ordered = sorted(entries, key=lambda entry: entry.name)
        for entry in ordered:
            if skip_hidden and entry.name.startswith("."):
                continue
            source_path = Path(entry.path)
            target_path = target / entry.name

            if entry.is_symlink():
                raise FolderSnapshotError(
                    f"symlinks are not supported in a folder snapshot: {source_path}"
                )

            if entry.is_dir(follow_symlinks=False):
                target_path.mkdir()
                directories += 1
                child_files, child_dirs, child_bytes = _clone_tree(
                    source_path,
                    target_path,
                    skip_hidden=skip_hidden,
                )
                files += child_files
                directories += child_dirs
                size_bytes += child_bytes
                fsync_directory(target_path)
                continue

            if not entry.is_file(follow_symlinks=False):
                raise FolderSnapshotError(
                    f"unsupported filesystem entry in snapshot source: {source_path}"
                )

            try:
                os.link(
                    source_path,
                    target_path,
                    follow_symlinks=False,
                )
            except OSError as exc:
                raise FolderSnapshotError(
                    "cannot create hardlink for "
                    f"'{source_path}' in snapshot: {exc}. "
                    "The source and target must be on the same filesystem."
                ) from exc

            files += 1
            size_bytes += entry.stat(follow_symlinks=False).st_size

    return files, directories, size_bytes


def snapshot_folder(
    source: Path | str,
    target: Path | str | None = None,
    *,
    skip_hidden: bool = False,
) -> FolderSnapshot:
    """Create a hardlink snapshot of ``source`` at ``target``.

    ``target`` defaults to a sibling named
    ``<source.name>.snapshot-<timestamp>-<random>``. The target is built under
    a temporary sibling name and appears only after the tree is complete.
    Symlinks and special files are rejected; regular files and directories are
    supported. With ``skip_hidden=True`` names starting with a dot (staging
    directories and atomic-write temp files) are omitted. The returned
    ``directories`` count excludes the target root.
    """

    source_path = _absolute(source)
    snapshot_id = _snapshot_id()
    if target is None:
        target_path = source_path.with_name(
            f"{source_path.name or 'root'}.snapshot-{snapshot_id}"
        )
    else:
        target_path = _absolute(target)

    _validate_paths(source_path, target_path)

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FolderSnapshotError(
            f"cannot create snapshot parent '{target_path.parent}': {exc}"
        ) from exc

    temporary = target_path.parent / (
        f".{target_path.name}.{uuid4().hex}.tmp"
    )
    created = False
    try:
        try:
            temporary.mkdir()
        except OSError as exc:
            raise FolderSnapshotError(
                f"cannot create temporary snapshot folder '{temporary}': {exc}"
            ) from exc
        created = True

        files, directories, size_bytes = _clone_tree(
            source_path,
            temporary,
            skip_hidden=skip_hidden,
        )
        fsync_directory(temporary)

        try:
            os.replace(temporary, target_path)
        except OSError as exc:
            raise FolderSnapshotError(
                f"cannot publish snapshot at '{target_path}': {exc}"
            ) from exc
        created = False

        try:
            fsync_directory(target_path.parent)
        except OSError as exc:
            raise FolderSnapshotError(
                f"cannot persist snapshot directory '{target_path.parent}': {exc}"
            ) from exc
    except Exception:
        if created:
            shutil.rmtree(temporary, ignore_errors=True)
        raise

    return FolderSnapshot(
        snapshot_id=snapshot_id,
        source=source_path,
        target=target_path,
        files=files,
        directories=directories,
        size_bytes=size_bytes,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
