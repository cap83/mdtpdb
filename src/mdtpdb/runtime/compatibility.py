# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""On-disk format versions supported by this build."""

from __future__ import annotations


def compatibility_matrix() -> dict:
    """Return the current format matrix reported by health and docs."""
    from mdtpdb.catalog.metadata.codec import SNAPSHOT_FORMAT
    from mdtpdb.catalog.persistence.template import (
        CATALOG_SCHEMA_VERSION,
        MIN_SUPPORTED_CATALOG_SCHEMA,
    )
    from mdtpdb.dml.scheduler.queue import DmlWal

    return {
        "catalog_schema": {
            "current": CATALOG_SCHEMA_VERSION,
            "min_supported": MIN_SUPPORTED_CATALOG_SCHEMA,
            "max_supported": CATALOG_SCHEMA_VERSION,
            "downgrade_supported": False,
        },
        "metadata_snapshot": {
            "current": SNAPSHOT_FORMAT,
            "min_supported": SNAPSHOT_FORMAT,
            "max_supported": SNAPSHOT_FORMAT,
            "downgrade_supported": False,
        },
        "dml_wal": {
            "current": DmlWal.VERSION,
            "min_supported": DmlWal.VERSION,
            "max_supported": DmlWal.VERSION,
            "downgrade_supported": False,
        },
    }
