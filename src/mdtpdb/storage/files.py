"""Filesystem helpers for managed parquet files.

The current contract is atomic visibility via write-to-temp + replace. Explicit
fsync/durability policy is intentionally not folded into this module yet; it is
tracked by the storage compatibility contract.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq


class FileStore:
    """File operations shared by catalog, DML and other writers."""

    @staticmethod
    def write_parquet_atomic(
        table: pa.Table,
        path: Path | str,
        *,
        compression: str | None = None,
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
                compression=compression,
                row_group_size=row_group_size,
            )
            temporary.replace(target)
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return target
