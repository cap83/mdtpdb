# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Read-only S3 helpers.

DuckDB's httpfs extension reads ``s3://`` URIs. MDTPDB loads it explicitly in
the parent and in each session; installations are deliberately not automatic
for arbitrary SQL functions.

Only external tables are supported for S3 in this iteration. Managed tables
(ingest, promotion, compaction) still require a local filesystem.
"""

from __future__ import annotations

from typing import Any

from mdtpdb.runtime.logger import log
from mdtpdb.sql.text import quote_string_literal


def is_s3_uri(value: str | None) -> bool:
    return bool(value) and str(value).lower().startswith("s3://")


def s3_glob(location: str) -> str:
    """Glob for read_parquet over an S3 prefix or a single parquet object."""
    value = str(location).rstrip("/")
    if value.lower().endswith(".parquet"):
        return value
    return f"{value}/**/*.parquet"


def configure_duckdb_s3(
    connection: Any,
    config: Any,
    install: bool = False,
) -> None:
    """Load httpfs and apply S3 credentials/settings to a DuckDB connection."""
    if not getattr(config, "enabled", False):
        return

    if install and getattr(config, "install_extension", True):
        try:
            connection.execute("INSTALL httpfs")
        except Exception as exc:
            # A preinstalled extension is enough; installation may be blocked
            # in an air-gapped deployment.
            log.info("s3: INSTALL httpfs skipped/failed: %s", exc)

    try:
        connection.execute("LOAD httpfs")
    except Exception as exc:
        raise RuntimeError(
            "cannot load DuckDB httpfs extension; install it in the image "
            "or allow the server to download it"
        ) from exc

    settings: list[tuple[str, str]] = []
    for key, value in (
        ("s3_region", getattr(config, "region", "")),
        ("s3_endpoint", getattr(config, "endpoint", "")),
        ("s3_access_key_id", getattr(config, "access_key_id", "")),
        ("s3_secret_access_key", getattr(config, "secret_access_key", "")),
        ("s3_session_token", getattr(config, "session_token", "")),
        ("s3_url_style", getattr(config, "url_style", "")),
    ):
        if value:
            settings.append((key, str(value)))

    for key, value in settings:
        connection.execute(f"SET {key} = {quote_string_literal(value)}")

    connection.execute(
        "SET s3_use_ssl = " + ("true" if getattr(config, "use_ssl", True) else "false")
    )
