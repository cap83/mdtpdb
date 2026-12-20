# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Filesystem helpers for managed parquet files.

The contract is atomic visibility via write-to-temp + replace. Before the
rename the temporary parquet file is fsynced; after it the parent directory is
fsynced on platforms that support directory fsync. This makes the file
durable before a manifest commit can reference it.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from mdtpdb.storage.parquet import (
    DEFAULT_PARQUET_COMPRESSION,
    pyarrow_compression,
)


def fsync_file(path: Path | str) -> None:
    """Flush a file's data and metadata to the storage device.

    Windows rejects ``fsync`` on a read-only handle, and every managed file
    here is writable, so open it read/write.
    """
    with open(path, "rb+") as handle:
        os.fsync(handle.fileno())


def fsync_directory(path: Path | str) -> None:
    """Persist a directory entry after a rename.

    Windows does not support opening a directory for fsync; on POSIX this is
    required so that the new name survives a power loss.
    """
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(str(path), flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class FileStore:
    """File operations shared by catalog, DML and other writers."""

    @staticmethod
    def write_parquet_atomic(
        table: pa.Table,
        path: Path | str,
        *,
        compression: str | None = DEFAULT_PARQUET_COMPRESSION,
        row_group_size: int | None = None,
    ) -> Path:
        """Write parquet through a sibling temp file and atomically replace it."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            pq.write_table(
                table,
                temporary,
                compression=pyarrow_compression(compression),
                row_group_size=row_group_size,
            )
            fsync_file(temporary)
            temporary.replace(target)
            fsync_directory(target.parent)
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return target
