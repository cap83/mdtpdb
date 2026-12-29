# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Administrator-facing catalog replication status view."""

from __future__ import annotations

from datetime import datetime, timezone

import pyarrow as pa

REPLICATION_STATUS_SCHEMA = pa.schema(
    [
        ("role", pa.string()),
        ("read_only", pa.bool_()),
        ("cluster_id", pa.string()),
        ("node_id", pa.string()),
        ("epoch", pa.int64()),
        ("state", pa.string()),
        ("applied_version", pa.int64()),
        ("primary_version", pa.int64()),
        ("lag_versions", pa.int64()),
        ("primary_url", pa.string()),
        ("listen", pa.string()),
        ("last_apply_at", pa.timestamp("us")),
        ("last_checked_at", pa.timestamp("us")),
        ("last_change_at", pa.timestamp("us")),
        ("last_error", pa.string()),
    ]
)


def _timestamp(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(
            float(value),
            tz=timezone.utc,
        ).replace(tzinfo=None)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    return None


def replication_status_table(rows: list[dict]) -> pa.Table:
    normalized = []
    for row in rows or []:
        normalized.append(
            {
                "role": row.get("role"),
                "read_only": bool(row.get("read_only", False)),
                "cluster_id": row.get("cluster_id"),
                "node_id": row.get("node_id"),
                "epoch": int(row.get("epoch") or 0),
                "state": row.get("state"),
                "applied_version": row.get("applied_version"),
                "primary_version": row.get("primary_version"),
                "lag_versions": row.get("lag_versions"),
                "primary_url": row.get("primary_url"),
                "listen": row.get("listen"),
                "last_apply_at": _timestamp(row.get("last_apply_at")),
                "last_checked_at": _timestamp(row.get("last_checked_at")),
                "last_change_at": _timestamp(row.get("last_change_at")),
                "last_error": row.get("last_error"),
            }
        )
    return pa.Table.from_pylist(normalized, schema=REPLICATION_STATUS_SCHEMA)
