# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Server information exposed to typed and SQL clients."""

from __future__ import annotations

import duckdb
import pyarrow as pa

from mdtpdb import __version__
from mdtpdb.runtime.api_version import (
    API_MAJOR,
    API_VERSION,
    SUPPORTED_API_VERSIONS,
)

CAPABILITIES = (
    "flight_sql",
    "mdtp_flight",
    "system_views",
    "session_resources",
    "users",
    "roles",
    "settings",
    "pg_compatibility",
    "catalog_replication",
)

SERVER_INFO_SCHEMA = pa.schema(
    [
        ("product_name", pa.string()),
        ("server_version", pa.string()),
        ("duckdb_version", pa.string()),
        ("api_version", pa.string()),
        ("wire_protocol", pa.string()),
        ("capabilities", pa.list_(pa.string())),
        ("flight_sql", pa.bool_()),
        ("system_views", pa.bool_()),
        ("transactions_supported", pa.bool_()),
        ("substrait_supported", pa.bool_()),
        ("active_sessions", pa.int64()),
        ("catalog_snapshot", pa.int64()),
        ("mode", pa.string()),
        ("read_only", pa.bool_()),
        ("api_major", pa.int32()),
        ("supported_api_versions", pa.list_(pa.string())),
    ]
)


def server_info_row(server) -> dict:
    health = server.health()
    state = getattr(server, "replication_state", None)
    mode = getattr(state, "role", None) or "standalone"
    read_only = (
        bool(server.is_read_only())
        if hasattr(server, "is_read_only")
        else bool(getattr(server, "read_only", False))
    )
    return {
        "product_name": "ModiTopDB",
        "server_version": __version__,
        "duckdb_version": duckdb.__version__,
        "api_version": API_VERSION,
        "wire_protocol": "mdtpdb.flight",
        "capabilities": list(CAPABILITIES),
        "flight_sql": True,
        "system_views": True,
        "transactions_supported": False,
        "substrait_supported": False,
        "active_sessions": int(health.get("sessions") or 0),
        "catalog_snapshot": int(health.get("catalog_snapshot") or 0),
        "mode": mode,
        "read_only": read_only,
        "api_major": API_MAJOR,
        "supported_api_versions": list(SUPPORTED_API_VERSIONS),
    }
