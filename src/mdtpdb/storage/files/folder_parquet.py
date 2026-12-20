# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Introspection of a folder with parquet files.

An MDTPDB permanent table is a folder of parquet files. To register it in
the catalog we need its columns: names, types, nullability. DuckDB does this
over the glob `folder/**/*.parquet` with `union_by_name = true` (files may
have different column sets).
"""

from pathlib import Path

import duckdb

from mdtpdb.catalog.metadata.model import ColumnMetadata
from mdtpdb.storage.files.s3 import is_s3_uri, s3_glob


class ParquetFolderError(Exception):
    """The folder is missing, is not a directory, or has no parquet files."""


def parquet_glob(directory) -> str:
    """Glob for read_parquet over a local folder or an S3 prefix."""
    if is_s3_uri(directory):
        return s3_glob(str(directory))

    path = Path(directory)

    if not path.exists():
        raise ParquetFolderError(f"folder does not exist: {path}")
    if not path.is_dir():
        raise ParquetFolderError(f"not a directory: {path}")

    if not any(path.rglob("*.parquet")):
        raise ParquetFolderError(f"no parquet files found in: {path}")

    return str(path / "**" / "*.parquet")


def describe_parquet(
    connection: duckdb.DuckDBPyConnection,
    directory,
    union_by_name: bool = True,
) -> list[dict]:
    """
    Folder columns in first-file order:

    [{"name": str, "data_type": str, "nullable": bool}, ...]
    """
    glob = parquet_glob(directory)

    try:
        rows = connection.execute(
            "DESCRIBE SELECT * FROM read_parquet(?, union_by_name = ?)",
            [glob, bool(union_by_name)],
        ).fetchall()
    except Exception as exc:
        raise ParquetFolderError(
            f"cannot read parquet at {directory}: {exc}"
        ) from exc

    return [
        {
            "name": row[0],
            "data_type": row[1],
            "nullable": str(row[2] or "").upper() == "YES",
        }
        for row in rows
    ]


def load_parquet_metadata(
    connection: duckdb.DuckDBPyConnection,
    directory,
    is_union_by_name: bool = True,
) -> list[ColumnMetadata]:
    """Folder columns as catalog objects (table_id is not known yet)."""
    return [
        ColumnMetadata(
            table_id=-1,
            name=column["name"],
            data_type=column["data_type"],
            nullable=column["nullable"],
            ordinal=index,
        )
        for index, column in enumerate(
            describe_parquet(connection, directory, union_by_name=is_union_by_name)
        )
    ]
