# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Parquet compression policy shared by all managed-file writers."""

from __future__ import annotations

PARQUET_COMPRESSION_VALUES = ("snappy", "zstd", "none")
DEFAULT_PARQUET_COMPRESSION = "snappy"


def normalize_parquet_compression(value: str | None) -> str:
    """Validate and normalize a user-facing compression setting."""
    if not isinstance(value, str):
        raise ValueError(
            "parquet compression must be one of: "
            + ", ".join(PARQUET_COMPRESSION_VALUES)
        )
    normalized = value.strip().lower()
    if normalized not in PARQUET_COMPRESSION_VALUES:
        raise ValueError(
            "parquet compression must be one of: "
            + ", ".join(PARQUET_COMPRESSION_VALUES)
        )
    return normalized


def pyarrow_compression(value: str | None) -> str | None:
    """Translate the policy to a PyArrow compression argument.

    ``None`` is preserved for callers that explicitly request the low-level
    "no compression" behavior. The configured value ``none`` is normalized to
    ``None`` because PyArrow's Parquet writer treats it as uncompressed.
    """
    if value is None:
        return None
    normalized = normalize_parquet_compression(value)
    return None if normalized == "none" else normalized


def duckdb_compression(value: str | None) -> str:
    """Return the DuckDB COPY COMPRESSION token for the policy."""
    normalized = normalize_parquet_compression(value)
    return "UNCOMPRESSED" if normalized == "none" else normalized.upper()
