# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Shared read-only-mode errors and admin-call classification."""

from __future__ import annotations

from mdtpdb.sql.rewrite import RewriteError

READ_ONLY_SQLSTATE = "25006"

# Admin calls that mutate persistent state or create/remove files. Calls not
# listed here (settings, status, cancel/kill, settings queries) stay available
# on a read-only server unless a lower layer adds a more precise guard.
MUTATING_ADMIN_CALLS = frozenset(
    {
        "mdp_backup_metadata",
        "mdp_full_backup",
        "mdp_import_duckdb",
        "mdp_dml_wal_reset",
        "mdp_cancel_dml",
        "mdp_compact",
        "mdp_finish_snapshot",
        "mdp_delete_snapshot",
    }
)


def read_only_error(action: str = "writes") -> RewriteError:
    """Return a client-facing SQLSTATE 25006 error."""
    return RewriteError(
        f"server is read-only: {action} is not allowed",
        READ_ONLY_SQLSTATE,
    )
