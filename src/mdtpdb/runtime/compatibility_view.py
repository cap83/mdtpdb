# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL/Flight interface compatibility rows for clients."""

from __future__ import annotations

import pyarrow as pa

COMPATIBILITY_SCHEMA = pa.schema(
    [
        ("feature", pa.string()),
        ("pg_syntax", pa.string()),
        ("flight_api", pa.string()),
        ("status", pa.string()),
        ("notes", pa.string()),
    ]
)

COMPATIBILITY_ROWS = (
    {
        "feature": "system_views",
        "pg_syntax": "SELECT ... FROM mdp.*",
        "flight_api": "Flight SQL query; ListSystemViews",
        "status": "native",
        "notes": "Same system query engine as PostgreSQL.",
    },
    {
        "feature": "session_resources",
        "pg_syntax": "SET mdp_memory_limit / SET mdp_threads",
        "flight_api": "GetSessionResources; SetSessionResources; Flight SQL update",
        "status": "native",
        "notes": "Effective and requested values are reported.",
    },
    {
        "feature": "users",
        "pg_syntax": "CREATE/ALTER/DROP USER",
        "flight_api": "ListUsers; GetUser; CreateUser; SetPassword; DropUser; SQL UPDATE",
        "status": "native",
        "notes": "Passwords are never returned.",
    },
    {
        "feature": "roles",
        "pg_syntax": "CREATE/DROP ROLE; GRANT/REVOKE role",
        "flight_api": "ListRoles; GetRole; CreateRole; DropRole; GrantRole; RevokeRole; SQL UPDATE",
        "status": "native",
        "notes": "Role operations require superuser.",
    },
    {
        "feature": "object_privileges",
        "pg_syntax": "GRANT/REVOKE ... ON ...",
        "flight_api": "Flight SQL CommandStatementUpdate",
        "status": "native",
        "notes": "Catalog DDL/privileges share SqlCommandDispatcher.",
    },
    {
        "feature": "default_privileges",
        "pg_syntax": "mdp_alter_default_privileges(...)",
        "flight_api": "AlterDefaultPrivileges",
        "status": "native",
        "notes": "Same catalog command as the PostgreSQL frontend.",
    },
    {
        "feature": "settings",
        "pg_syntax": "SHOW/SET PostgreSQL GUCs",
        "flight_api": "GetSettings (read-only); mdp.settings",
        "status": "compatibility_only",
        "notes": "PostgreSQL GUC SET is a no-op compatibility shim.",
    },
    {
        "feature": "pg_catalog_metadata",
        "pg_syntax": "pg_catalog / information_schema",
        "flight_api": "Flight SQL metadata commands",
        "status": "compatibility_only",
        "notes": "Flight SQL exposes standard catalog metadata.",
    },
    {
        "feature": "transaction_control",
        "pg_syntax": "BEGIN / COMMIT / ROLLBACK",
        "flight_api": "unsupported",
        "status": "unsupported",
        "notes": "Flight SQL transactions are not advertised.",
    },
    {
        "feature": "substrait",
        "pg_syntax": "Substrait plan",
        "flight_api": "unsupported",
        "status": "unsupported",
        "notes": "SQL is the supported query surface.",
    },
    {
        "feature": "command_tags",
        "pg_syntax": "INSERT n / UPDATE n tags",
        "flight_api": "DoPutUpdateResult.record_count",
        "status": "compatibility_only",
        "notes": "Flight SQL returns structured result counts.",
    },
    {
        "feature": "cancel_kill",
        "pg_syntax": "mdp_cancel_query / mdp_kill_session",
        "flight_api": "CancelQuery; KillSession; SQL mdp_cancel/mdp_kill",
        "status": "native",
        "notes": "Authorization remains enforced by the server.",
    },
)
