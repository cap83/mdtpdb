# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Protocol-neutral administrative SQL parsing and execution."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

import pyarrow as pa
import sqlglot
from sqlglot import exp

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.session_settings import (
    SessionSettingError,
    canonical_session_setting,
)
from mdtpdb.sql.dialect import MdtpDuckDB
from mdtpdb.sql.readonly import MUTATING_ADMIN_CALLS, read_only_error
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.sql.text import strip_leading_comments

_USER_NAME = r'(?:"(?P<quoted>[^"]+)"|(?P<plain>[A-Za-z_][A-Za-z0-9_.-]*))'
_CREATE_USER = re.compile(
    rf"^\s*create\s+user\s+{_USER_NAME}\s+"
    r"(?:with\s+)?password\s+'(?P<password>(?:''|[^'])*)'"
    r"(?:\s+(?P<superuser>superuser))?\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_USER = re.compile(
    rf"^\s*alter\s+user\s+{_USER_NAME}\s+"
    r"(?:with\s+)?password\s+'(?P<password>(?:''|[^'])*)'\s*;?\s*$",
    re.IGNORECASE,
)
_ROLE_IDENT = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_.-]*)'
_DROP_USER = re.compile(
    rf"^\s*drop\s+user\s+(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<user>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_CREATE_ROLE = re.compile(
    rf"^\s*create\s+role\s+(?P<role>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_DROP_ROLE = re.compile(
    rf"^\s*drop\s+role\s+(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<role>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_ROLE_MEMBERSHIP = re.compile(
    rf"^\s*(?P<action>grant|revoke)\s+(?P<role>{_ROLE_IDENT})\s+"
    rf"(?P<direction>to|from)\s+(?P<user>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)

_BACKUP_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_backup_metadata\s*\(\s*"
    r"'(?P<path>(?:[^']|'')*)'\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_FULL_BACKUP_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_full_backup\s*\(\s*"
    r"'(?P<path>(?:[^']|'')*)'\s*,\s*"
    r"'(?P<database>(?:[^']|'')*)'"
    r"(?:\s*,\s*(?P<ttl>[0-9]+)\s*)?"
    r"\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_IMPORT_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_import_duckdb\s*\(\s*"
    r"'(?P<path>(?:[^']|'')*)'"
    r"(?:\s*,\s*'(?P<name>(?:[^']|'')*)')?"
    r"\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_DML_WAL_RESET_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_dml_wal_reset\s*"
    r"\(\s*'(?P<confirm>[^']*)'\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_CANCEL_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_cancel\s*\(\s*'([^']+)'\s*\)\s*;?\s*$",
    re.IGNORECASE,
)
_KILL_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_kill\s*\(\s*'([^']+)'\s*\)\s*;?\s*$",
    re.IGNORECASE,
)
_CANCEL_DML_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_cancel_dml\s*\(\s*'([^']+)'\s*\)\s*;?\s*$",
    re.IGNORECASE,
)
_COMPACT_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_compact\s*\(\s*"
    r"(?:(?:'(?P<database>(?:[^']|'')*)'\s*)?"
    r"(?:,\s*'(?P<schema>(?:[^']|'')*)'\s*)?"
    r"(?:,\s*'(?P<table>(?:[^']|'')*)'\s*)?"
    r"(?:,\s*(?P<force>true|false|1|0)\s*)?)"
    r"\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_REPLICATION_STATUS_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_replication_status\s*"
    r"\(\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_PROMOTE_REPLICA_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_promote_replica\s*"
    r"\(\s*(?P<force>true|false|1|0)?\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_SET_SETTING_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_set_setting\s*\(\s*"
    r"'(?P<name>(?:[^']|'')*)'\s*,\s*"
    r"'(?P<value>(?:[^']|'')*)'\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_GET_SETTING_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?mdp_get_setting\s*\(\s*"
    r"'(?P<name>(?:[^']|'')*)'\s*\)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_GET_DDL_CALL = re.compile(
    r"^\s*select\s+(?:\*\s+from\s+)?"
    r"(?P<function>mdp_get_ddl|mdp_script_ddl)\s*\(\s*"
    r"'(?P<object>(?:[^']|'')*)'\s*\)"
    r"(?:\s+as\s+(?:(?P<quoted_alias>\"(?:[^\"]|\"\")*\")|"
    r"(?P<plain_alias>[A-Za-z_][A-Za-z0-9_$]*)))?\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)

_BACKUP_SCHEMA = pa.schema(
    [
        ("path", pa.string()),
        ("size_bytes", pa.int64()),
        ("source_database", pa.string()),
        ("snapshot_version", pa.int64()),
    ]
)
_REPLICATION_STATUS_SCHEMA = pa.schema(
    [
        ("role", pa.string()),
        ("read_only", pa.bool_()),
        ("cluster_id", pa.string()),
        ("node_id", pa.string()),
        ("epoch", pa.int64()),
        ("applied_version", pa.int64()),
        ("state", pa.string()),
        ("last_error", pa.string()),
    ]
)
_PROMOTE_REPLICA_SCHEMA = pa.schema(
    [
        ("promoted", pa.bool_()),
        ("role", pa.string()),
        ("epoch", pa.int64()),
        ("read_only", pa.bool_()),
        ("promoted_at", pa.float64()),
    ]
)
_FULL_BACKUP_SCHEMA = pa.schema(
    [
        ("database", pa.string()),
        ("metadata_path", pa.string()),
        ("restore_manifest_path", pa.string()),
        ("catalog_version", pa.int64()),
        ("snapshot_count", pa.int64()),
        ("snapshot_ids", pa.string()),
        ("metadata_size_bytes", pa.int64()),
    ]
)
_IMPORT_SCHEMA = pa.schema(
    [
        ("database", pa.string()),
        ("schemas", pa.int64()),
        ("tables", pa.int64()),
        ("rows", pa.int64()),
        ("views_skipped", pa.int64()),
        ("location", pa.string()),
    ]
)
_DML_WAL_RESET_SCHEMA = pa.schema(
    [
        ("status", pa.string()),
        ("archived_path", pa.string()),
        ("canceled_jobs", pa.int64()),
    ]
)
_CANCEL_SCHEMA = pa.schema(
    [
        ("session_id", pa.string()),
        ("user_name", pa.string()),
        ("cancelled", pa.bool_()),
    ]
)
_KILL_SCHEMA = pa.schema(
    [
        ("session_id", pa.string()),
        ("user_name", pa.string()),
        ("killed", pa.bool_()),
    ]
)
_CANCEL_DML_SCHEMA = pa.schema(
    [
        ("operation_id", pa.string()),
        ("cancelled", pa.bool_()),
        ("status", pa.string()),
        ("error", pa.string()),
    ]
)
_COMPACT_SCHEMA = pa.schema(
    [
        ("database", pa.string()),
        ("compacted", pa.int64()),
        ("timeout", pa.bool_()),
        ("tables", pa.string()),
    ]
)
_SET_SETTING_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("previous", pa.string()),
        ("value", pa.string()),
    ]
)
_GET_SETTING_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("value", pa.string()),
    ]
)


def _strip_comments(sql: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", text)


def _decode_literal(value: str | None) -> str | None:
    if value is None:
        return None
    return value.replace("''", "'")


def _ident(value: str) -> str:
    return value.strip().strip('"')


def parse_use_database(
    sql: str,
    *,
    expression: exp.Expression | None = None,
    text: str | None = None,
) -> str | None:
    """Decode ``USE [DATABASE] <database>`` for the current session."""
    text = (
        text if text is not None else strip_leading_comments(sql)
    ).strip().rstrip(";").strip()
    if not text or not re.match(r"^use\b", text, re.IGNORECASE):
        return None
    if expression is None:
        try:
            expression = sqlglot.parse_one(text, read=MdtpDuckDB)
        except Exception as exc:
            raise RewriteError(
                "USE syntax: USE <database>",
                "42601",
            ) from exc
    if not isinstance(expression, exp.Use):
        raise RewriteError("USE syntax: USE <database>", "42601")
    kind = expression.args.get("kind")
    if kind is not None:
        kind_name = getattr(kind, "name", None) or str(kind)
        if str(kind_name).upper() != "DATABASE":
            raise RewriteError("USE syntax: USE <database>", "42601")
    target = expression.this
    if (
        not isinstance(target, exp.Table)
        or target.args.get("catalog") is not None
        or target.args.get("db") is not None
    ):
        raise RewriteError("USE syntax: USE <database>", "42601")
    name = target.name
    if not name:
        raise RewriteError("USE syntax: USE <database>", "42601")
    return str(name)


def parse_user_command(
    sql: str,
    *,
    text: str | None = None,
) -> dict | None:
    text = (text if text is not None else _strip_comments(sql)).strip()
    match = _DROP_USER.match(text)
    if match is not None:
        return {
            "kind": "drop",
            "name": _ident(match.group("user")),
            "if_exists": bool(match.group("if_exists")),
        }
    match = _CREATE_USER.match(text)
    if match is not None:
        name = match.group("quoted") or match.group("plain")
        return {
            "kind": "create",
            "name": name,
            "password": match.group("password").replace("''", "'"),
            "superuser": bool(match.group("superuser")),
        }
    match = _ALTER_USER.match(text)
    if match is not None:
        name = match.group("quoted") or match.group("plain")
        return {
            "kind": "alter",
            "name": name,
            "password": match.group("password").replace("''", "'"),
        }
    return None


def parse_role_command(
    sql: str,
    *,
    text: str | None = None,
) -> dict | None:
    text = (text if text is not None else _strip_comments(sql)).strip()
    match = _CREATE_ROLE.match(text)
    if match is not None:
        return {"kind": "create", "role": _ident(match.group("role"))}
    match = _DROP_ROLE.match(text)
    if match is not None:
        return {
            "kind": "drop",
            "role": _ident(match.group("role")),
            "if_exists": bool(match.group("if_exists")),
        }
    match = _ROLE_MEMBERSHIP.match(text)
    if match is not None:
        return {
            "kind": match.group("action").lower(),
            "role": _ident(match.group("role")),
            "user": _ident(match.group("user")),
        }
    return None


@dataclass(frozen=True)
class AdminSqlCall:
    name: str
    args: dict


def parse_admin_call(
    sql: str,
    *,
    text: str | None = None,
) -> AdminSqlCall | None:
    text = text if text is not None else _strip_comments(sql)
    match = _BACKUP_CALL.match(text)
    if match is not None:
        return AdminSqlCall(
            "mdp_backup_metadata",
            {"path": _decode_literal(match.group("path"))},
        )
    match = _FULL_BACKUP_CALL.match(text)
    if match is not None:
        ttl = match.group("ttl")
        return AdminSqlCall(
            "mdp_full_backup",
            {
                "path": _decode_literal(match.group("path")),
                "database": _decode_literal(match.group("database")),
                "ttl_seconds": int(ttl) if ttl is not None else None,
            },
        )
    match = _IMPORT_CALL.match(text)
    if match is not None:
        return AdminSqlCall(
            "mdp_import_duckdb",
            {
                "path": _decode_literal(match.group("path")),
                "name": _decode_literal(match.group("name")),
            },
        )
    match = _DML_WAL_RESET_CALL.match(text)
    if match is not None:
        return AdminSqlCall(
            "mdp_dml_wal_reset",
            {"confirm": match.group("confirm")},
        )
    match = _CANCEL_CALL.match(text)
    if match is not None:
        return AdminSqlCall("mdp_cancel", {"session_id": match.group(1)})
    match = _KILL_CALL.match(text)
    if match is not None:
        return AdminSqlCall("mdp_kill", {"session_id": match.group(1)})
    match = _CANCEL_DML_CALL.match(text)
    if match is not None:
        return AdminSqlCall(
            "mdp_cancel_dml",
            {"operation_id": match.group(1)},
        )
    match = _COMPACT_CALL.match(text)
    if match is not None:
        force = (match.group("force") or "true").lower()
        return AdminSqlCall(
            "mdp_compact",
            {
                "database": _decode_literal(match.group("database")),
                "schema": _decode_literal(match.group("schema")),
                "table": _decode_literal(match.group("table")),
                "force": force in ("true", "1"),
            },
        )
    match = _REPLICATION_STATUS_CALL.match(text)
    if match is not None:
        return AdminSqlCall("mdp_replication_status", {})
    match = _PROMOTE_REPLICA_CALL.match(text)
    if match is not None:
        raw = match.group("force")
        force = raw is not None and raw.lower() in ("true", "1")
        return AdminSqlCall("mdp_promote_replica", {"force": force})
    match = _SET_SETTING_CALL.match(text)
    if match is not None:
        return AdminSqlCall(
            "mdp_set_setting",
            {
                "name": _decode_literal(match.group("name")),
                "value": _decode_literal(match.group("value")),
            },
        )
    match = _GET_SETTING_CALL.match(text)
    if match is not None:
        return AdminSqlCall(
            "mdp_get_setting",
            {"name": _decode_literal(match.group("name"))},
        )
    match = _GET_DDL_CALL.match(text)
    if match is not None:
        quoted_alias = match.group("quoted_alias")
        alias = match.group("plain_alias")
        if quoted_alias is not None:
            alias = quoted_alias[1:-1].replace('""', '"')
        return AdminSqlCall(
            "mdp_get_ddl",
            {
                "object": _decode_literal(match.group("object")),
                "alias": alias,
            },
        )
    return None


class AdminSqlExecutor:
    """Execute administrative SQL for protocol adapters."""

    def __init__(self, server) -> None:
        self.server = server

    def _require_superuser(self, user: str | None, operation: str) -> None:
        if self.server.users_configured() and not self.server.is_superuser(user):
            raise RewriteError(
                f"permission denied: {operation} requires a superuser",
                "42501",
            )

    def execute_user(
        self,
        command: dict,
        *,
        user: str | None,
    ) -> None:
        if self.server.user_must_change_password(user):
            target = command.get("name", "")
            is_self_alter = (
                command["kind"] == "alter"
                and target.lower() in ("current_user", "self", (user or "").lower())
            )
            if not is_self_alter:
                raise RewriteError(
                    "password change required: "
                    "ALTER USER current_user WITH PASSWORD '<new password>'",
                    "28000",
                )

        kind = command["kind"]
        if kind == "create":
            self._require_superuser(user, "CREATE USER")
            self.server.create_user(
                command["name"],
                command["password"],
                is_superuser=command["superuser"],
            )
            return
        if kind == "drop":
            self.server.drop_user(
                command["name"],
                if_exists=bool(command.get("if_exists")),
                user=user,
            )
            return
        target = command["name"]
        if target.lower() in ("current_user", "self"):
            target = user or ""
        self.server.change_password(
            target,
            command["password"],
            user,
        )

    def execute_role(self, command: dict, *, user: str | None) -> dict:
        kind = command["kind"]
        if kind == "create":
            return self.server.catalog.create_role(
                command["role"],
                user=user,
            )
        if kind == "drop":
            return self.server.catalog.drop_role(
                command["role"],
                if_exists=bool(command.get("if_exists")),
                user=user,
            )
        if kind == "grant":
            return self.server.catalog.grant_role(
                command["role"],
                command["user"],
                user=user,
            )
        return self.server.catalog.revoke_role(
            command["role"],
            command["user"],
            user=user,
        )

    def execute_call(
        self,
        call: AdminSqlCall,
        *,
        user: str | None,
        session_id: str | None,
        database: str | None = None,
        schema: str | None = None,
    ) -> pa.Table:
        try:
            return self._execute_call(
                call,
                user=user,
                session_id=session_id,
                database=database,
                schema=schema,
            )
        except PermissionError as exc:
            raise RewriteError(str(exc), "42501") from exc

    def _execute_call(
        self,
        call: AdminSqlCall,
        *,
        user: str | None,
        session_id: str | None,
        database: str | None = None,
        schema: str | None = None,
    ) -> pa.Table:
        read_only = getattr(self.server, "is_read_only", None)
        if (
            call.name in MUTATING_ADMIN_CALLS
            and callable(read_only)
            and read_only()
        ):
            raise read_only_error(call.name)
        if call.name == "mdp_replication_status":
            result = self.server.replication_status()
            return pa.Table.from_pylist(
                [
                    {
                        "role": result.get("role"),
                        "read_only": bool(result.get("read_only")),
                        "cluster_id": result.get("cluster_id"),
                        "node_id": result.get("node_id"),
                        "epoch": int(result.get("epoch") or 0),
                        "applied_version": (
                            int(result["applied_version"])
                            if result.get("applied_version") is not None
                            else None
                        ),
                        "state": result.get("state"),
                        "last_error": result.get("last_error"),
                    }
                ],
                schema=_REPLICATION_STATUS_SCHEMA,
            )
        if call.name == "mdp_promote_replica":
            self._require_superuser(user, "PROMOTE REPLICA")
            result = self.server.promote_replica(
                force=bool(call.args.get("force")),
                user=user,
            )
            return pa.Table.from_pylist(
                [
                    {
                        "promoted": bool(result.get("promoted")),
                        "role": result.get("role"),
                        "epoch": int(result.get("epoch") or 0),
                        "read_only": bool(result.get("read_only")),
                        "promoted_at": float(
                            result.get("promoted_at") or 0
                        ),
                    }
                ],
                schema=_PROMOTE_REPLICA_SCHEMA,
            )

        if call.name == "mdp_set_setting":
            try:
                name = canonical_session_setting(call.args.get("name"))
            except SessionSettingError as exc:
                raise RewriteError(str(exc), "0A000") from exc
            value = call.args.get("value")
            if not isinstance(value, str):
                raise RewriteError(
                    "mdp_set_setting value must be a string",
                    "22023",
                )
            if not session_id:
                raise RewriteError(
                    "session is not available for session settings",
                    "08003",
                )
            result = self.server.set_session_setting(
                session_id,
                name,
                value,
                requester=user,
            )
            return pa.Table.from_pylist(
                [result],
                schema=_SET_SETTING_SCHEMA,
            )

        if call.name == "mdp_get_setting":
            try:
                name = canonical_session_setting(call.args.get("name"))
            except SessionSettingError as exc:
                raise RewriteError(str(exc), "0A000") from exc
            if not session_id:
                raise RewriteError(
                    "session is not available for session settings",
                    "08003",
                )
            result = self.server.get_session_setting(
                session_id,
                name,
                requester=user,
            )
            return pa.Table.from_pylist(
                [result],
                schema=_GET_SETTING_SCHEMA,
            )

        if call.name == "mdp_get_ddl":
            try:
                ddl = self.server.catalog.get_ddl(
                    str(call.args.get("object") or ""),
                    database_hint=database,
                    schema_hint=schema,
                    user=user,
                )
            except CatalogError as exc:
                raise RewriteError(str(exc), "42704") from exc
            column = call.args.get("alias") or "ddl"
            return pa.table({column: [ddl]})

        if call.name == "mdp_backup_metadata":
            result = self.server.backup_metadata(
                str(call.args["path"] or ""),
                user=user,
            )
            return pa.Table.from_pylist(
                [
                    {
                        "path": result["path"],
                        "size_bytes": int(result["size_bytes"]),
                        "source_database": result["source_database"],
                        "snapshot_version": int(result["snapshot_version"]),
                    }
                ],
                schema=_BACKUP_SCHEMA,
            )

        if call.name == "mdp_full_backup":
            self._require_superuser(user, "FULL BACKUP")
            result = self.server.begin_backup(
                str(call.args["path"] or ""),
                database=str(call.args.get("database") or ""),
                ttl_seconds=call.args.get("ttl_seconds"),
                user=user,
            )
            metadata = result.get("metadata") or {}
            return pa.Table.from_pylist(
                [
                    {
                        "database": result.get("database"),
                        "metadata_path": result.get("metadata_path"),
                        "restore_manifest_path": result.get(
                            "restore_manifest_path"
                        ),
                        "catalog_version": int(
                            result.get("catalog_version") or 0
                        ),
                        "snapshot_count": len(
                            result.get("snapshot_ids") or []
                        ),
                        "snapshot_ids": json.dumps(
                            result.get("snapshot_ids") or []
                        ),
                        "metadata_size_bytes": int(
                            metadata.get("size_bytes") or 0
                        ),
                    }
                ],
                schema=_FULL_BACKUP_SCHEMA,
            )

        if call.name == "mdp_import_duckdb":
            result = self.server.catalog.import_duckdb(
                str(call.args["path"] or ""),
                call.args.get("name") or None,
                user=user,
            )
            return pa.Table.from_pylist(
                [
                    {
                        "database": result["database"],
                        "schemas": int(result["schemas"]),
                        "tables": int(result["tables"]),
                        "rows": int(result["rows"]),
                        "views_skipped": int(result["views_skipped"]),
                        "location": result["location"],
                    }
                ],
                schema=_IMPORT_SCHEMA,
            )

        if call.name == "mdp_dml_wal_reset":
            if call.args.get("confirm") != "RESET":
                raise RewriteError(
                    "mdp_dml_wal_reset requires the literal 'RESET'",
                    "22023",
                )
            result = self.server.reset_dml_wal(user=user)
            return pa.Table.from_pylist(
                [
                    {
                        "status": result["status"],
                        "archived_path": result.get("archived_path"),
                        "canceled_jobs": int(result.get("canceled_jobs") or 0),
                    }
                ],
                schema=_DML_WAL_RESET_SCHEMA,
            )

        if call.name == "mdp_cancel":
            result = self.server.cancel_query(
                str(call.args["session_id"]),
                user,
            )
            return pa.Table.from_pylist(
                [
                    {
                        "session_id": result["session_id"],
                        "user_name": result["user_name"],
                        "cancelled": bool(result["cancelled"]),
                    }
                ],
                schema=_CANCEL_SCHEMA,
            )

        if call.name == "mdp_kill":
            result = self.server.kill_session(
                str(call.args["session_id"]),
                user,
                caller_session_id=session_id,
            )
            return pa.Table.from_pylist(
                [
                    {
                        "session_id": result["session_id"],
                        "user_name": result["user_name"],
                        "killed": bool(result["killed"]),
                    }
                ],
                schema=_KILL_SCHEMA,
            )

        if call.name == "mdp_cancel_dml":
            result = self.server.cancel_dml(
                str(call.args["operation_id"]),
                user,
            )
            return pa.Table.from_pylist(
                [
                    {
                        "operation_id": result.get("operation_id"),
                        "cancelled": bool(result.get("cancelled")),
                        "status": result.get("status"),
                        "error": result.get("error"),
                    }
                ],
                schema=_CANCEL_DML_SCHEMA,
            )

        if call.name == "mdp_compact":
            self._require_superuser(user, "COMPACT")
            result = self.server.compact(
                {
                    "database": call.args.get("database") or None,
                    "schema": call.args.get("schema") or None,
                    "table": call.args.get("table") or None,
                    "force": bool(call.args.get("force", True)),
                }
            )
            return pa.Table.from_pylist(
                [
                    {
                        "database": result.get("database"),
                        "compacted": int(result.get("compacted") or 0),
                        "timeout": bool(result.get("timeout")),
                        "tables": json.dumps(
                            result.get("tables") or [],
                            default=str,
                        ),
                    }
                ],
                schema=_COMPACT_SCHEMA,
            )

        raise ValueError(f"unknown admin SQL call: {call.name}")

    def schema(self, call: AdminSqlCall) -> pa.Schema:
        if call.name == "mdp_get_ddl":
            return pa.schema(
                [(call.args.get("alias") or "ddl", pa.string())]
            )
        return {
            "mdp_set_setting": _SET_SETTING_SCHEMA,
            "mdp_get_setting": _GET_SETTING_SCHEMA,
            "mdp_backup_metadata": _BACKUP_SCHEMA,
            "mdp_full_backup": _FULL_BACKUP_SCHEMA,
            "mdp_import_duckdb": _IMPORT_SCHEMA,
            "mdp_dml_wal_reset": _DML_WAL_RESET_SCHEMA,
            "mdp_cancel": _CANCEL_SCHEMA,
            "mdp_cancel_dml": _CANCEL_DML_SCHEMA,
            "mdp_kill": _KILL_SCHEMA,
            "mdp_compact": _COMPACT_SCHEMA,
            "mdp_replication_status": _REPLICATION_STATUS_SCHEMA,
            "mdp_promote_replica": _PROMOTE_REPLICA_SCHEMA,
        }[call.name]

    def empty_table(self, call: AdminSqlCall) -> pa.Table:
        return self.schema(call).empty_table()
