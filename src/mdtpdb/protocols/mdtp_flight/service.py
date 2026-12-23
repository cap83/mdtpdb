# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Coordinator-side implementation of the typed MDTP Flight API."""

from __future__ import annotations

import pyarrow as pa

from mdtpdb import __version__
from mdtpdb.catalog.api.commands import AlterDefaultPrivileges
from mdtpdb.protocols.mdtp_flight import MdtpFlight_pb2 as api
from mdtpdb.protocols.mdtp_flight.protocol import (
    ACTION_COMMANDS,
    COMMAND_ACTION,
    READ_COMMANDS,
    MdtpFlightProtocolError,
    pack_message,
    unpack_command,
)
from mdtpdb.runtime.resources import ResourceRequest
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.system_views.registry import SYSTEM_VIEWS
from mdtpdb.system_views.system import role_rows


SESSION_RESOURCES_SCHEMA = pa.schema(
    [
        ("memory_limit_bytes", pa.int64()),
        ("threads", pa.int32()),
        ("resource_mode", pa.string()),
        ("requested_memory_bytes", pa.int64()),
        ("requested_threads", pa.int32()),
    ]
)

ROLE_SCHEMA = pa.schema(
    [
        ("role_name", pa.string()),
        ("member_name", pa.string()),
    ]
)

USER_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("oid", pa.int64()),
        ("superuser", pa.bool_()),
        ("must_change_password", pa.bool_()),
        ("password_set", pa.bool_()),
    ]
)

SETTINGS_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("value", pa.string()),
        ("category", pa.string()),
        ("mutable", pa.bool_()),
        ("restart_required", pa.bool_()),
        ("source", pa.string()),
    ]
)

SERVER_INFO_SCHEMA = pa.schema(
    [
        ("product_name", pa.string()),
        ("server_version", pa.string()),
        ("api_version", pa.string()),
        ("wire_protocol", pa.string()),
        ("capabilities", pa.list_(pa.string())),
        ("flight_sql", pa.bool_()),
        ("system_views", pa.bool_()),
        ("transactions_supported", pa.bool_()),
        ("substrait_supported", pa.bool_()),
        ("active_sessions", pa.int64()),
        ("catalog_snapshot", pa.int64()),
    ]
)

SYSTEM_VIEW_SCHEMA = pa.schema(
    [
        ("name", pa.string()),
        ("description", pa.string()),
        ("example_sql", pa.string()),
    ]
)

COMPATIBILITY_SCHEMA = pa.schema(
    [
        ("feature", pa.string()),
        ("pg_syntax", pa.string()),
        ("flight_api", pa.string()),
        ("status", pa.string()),
        ("notes", pa.string()),
    ]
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
)

_SETTING_PATHS = (
    ("server.host", ("host",), "network"),
    ("server.pg_port", ("pg_port",), "network"),
    ("server.flight_port", ("flight_port",), "network"),
    ("server.default_database", ("default_db_name",), "catalog"),
    ("server.default_database_path", ("default_db_path",), "catalog"),
    ("server.metadata_database", ("metadata_db",), "catalog"),
    ("server.temp_root", ("temp_root",), "storage"),
    ("parquet.compression", ("parquet", "compression"), "storage"),
    ("sessions.max_sessions", ("sessions", "max_sessions"), "sessions"),
    (
        "sessions.max_sessions_per_user",
        ("sessions", "max_sessions_per_user"),
        "sessions",
    ),
    (
        "sessions.memory_per_session_mb",
        ("sessions", "memory_per_session_mb"),
        "sessions",
    ),
    (
        "sessions.threads_per_session",
        ("sessions", "threads_per_session"),
        "sessions",
    ),
    (
        "sessions.idle_timeout_seconds",
        ("sessions", "idle_timeout_seconds"),
        "sessions",
    ),
    ("dml.queue_size", ("dml", "queue_size"), "dml"),
    ("dml.insert_batch_jobs", ("dml", "insert_batch_jobs"), "dml"),
    ("dml.insert_batch_wait_ms", ("dml", "insert_batch_wait_ms"), "dml"),
    ("dml.max_parallel_workers", ("dml", "max_parallel_workers"), "dml"),
    ("dml.worker_memory_mb", ("dml", "worker_memory_mb"), "dml"),
    ("dml.worker_threads", ("dml", "worker_threads"), "dml"),
    ("compaction.enabled", ("compaction", "enabled"), "compaction"),
    (
        "compaction.interval_seconds",
        ("compaction", "interval_seconds"),
        "compaction",
    ),
    ("compaction.min_files", ("compaction", "min_files"), "compaction"),
    (
        "compaction.min_file_size_mb",
        ("compaction", "min_file_size_mb"),
        "compaction",
    ),
    ("workers.process_memory_mb", ("workers", "process_memory_mb"), "workers"),
    ("workers.cgroup_memory_mb", ("workers", "cgroup_memory_mb"), "workers"),
    ("ingestion.worker_processes", ("ingestion", "worker_processes"), "ingestion"),
    ("metrics.enabled", ("metrics", "enabled"), "metrics"),
    ("metrics.host", ("metrics", "host"), "metrics"),
    ("metrics.port", ("metrics", "port"), "metrics"),
    ("tls.enabled", ("tls", "enabled"), "tls"),
    ("s3.enabled", ("s3", "enabled"), "storage"),
    ("s3.region", ("s3", "region"), "storage"),
    ("s3.endpoint", ("s3", "endpoint"), "storage"),
)

_COMPATIBILITY_ROWS = (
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
        "flight_api": "ListUsers; GetUser; CreateUser; SetPassword; DropUser",
        "status": "native",
        "notes": "Passwords are never returned.",
    },
    {
        "feature": "roles",
        "pg_syntax": "CREATE/DROP ROLE; GRANT/REVOKE role",
        "flight_api": "ListRoles; GetRole; CreateRole; DropRole; GrantRole; RevokeRole",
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
        "flight_api": "GetSettings (read-only)",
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
        "flight_api": "CancelQuery; KillSession",
        "status": "native",
        "notes": "Authorization remains enforced by the server.",
    },
)


class MdtpFlightService:
    """Dispatch typed read commands and mutations for the Flight API."""

    def __init__(self, server) -> None:
        self.server = server
        self._read_handlers = {
            "GetServerInfoRequest": self._get_server_info,
            "ListSystemViewsRequest": self._list_system_views,
            "ListUsersRequest": self._list_users,
            "GetUserRequest": self._get_user,
            "ListRolesRequest": self._list_roles,
            "GetRoleRequest": self._get_role,
            "GetSettingsRequest": self._get_settings,
            "GetSessionResourcesRequest": self._get_session_resources,
            "GetCompatibilityInfoRequest": self._get_compatibility_info,
        }
        self._action_handlers = {
            "SetSessionResourcesRequest": self._set_session_resources,
            "CreateUserRequest": self._create_user,
            "DropUserRequest": self._drop_user,
            "SetPasswordRequest": self._set_password,
            "CreateRoleRequest": self._create_role,
            "DropRoleRequest": self._drop_role,
            "GrantRoleRequest": self._grant_role,
            "RevokeRoleRequest": self._revoke_role,
            "AlterDefaultPrivilegesRequest": self._alter_default_privileges,
            "BackupMetadataRequest": self._backup_metadata,
            "ImportDuckDBRequest": self._import_duckdb,
            "ResetDmlWalRequest": self._reset_dml_wal,
            "CancelQueryRequest": self._cancel_query,
            "KillSessionRequest": self._kill_session,
            "CompactRequest": self._compact,
        }

    # -- wire dispatch -----------------------------------------------------

    def read(self, raw: bytes, worker) -> pa.Table:
        parsed = unpack_command(
            raw,
            allowed=READ_COMMANDS,
            description="read command",
        )
        if parsed is None:
            raise MdtpFlightProtocolError(
                "descriptor is not an MDTP Flight read command"
            )
        name, message = parsed
        handler = self._read_handlers.get(name)
        if handler is None:
            raise MdtpFlightProtocolError(f"unsupported read command: {name}")
        return handler(message, worker)

    def action(self, action_type: str, raw: bytes, worker) -> bytes:
        if action_type != COMMAND_ACTION:
            raise MdtpFlightProtocolError(
                f"unsupported MDTP Flight action: {action_type}"
            )
        parsed = unpack_command(
            raw,
            allowed=ACTION_COMMANDS,
            description="command",
        )
        if parsed is None:
            raise MdtpFlightProtocolError(
                "action body is not an MDTP Flight command"
            )
        name, message = parsed
        if (
            name != "SetPasswordRequest"
            and self.server.user_must_change_password(worker.session.user)
        ):
            raise RewriteError(
                "password change required: use SetPassword",
                "28000",
            )
        handler = self._action_handlers.get(name)
        if handler is None:
            raise MdtpFlightProtocolError(f"unsupported command: {name}")
        result = handler(message, worker)
        return pack_message(result)

    # -- helpers -----------------------------------------------------------

    def _command_result(
        self,
        message: str,
        *,
        affected: int = 0,
        detail=None,
    ):
        result = api.CommandResult(message=message, affected=int(affected))
        if detail is not None:
            result.detail.Pack(detail)
        return result

    def _require_superuser(self, worker, operation: str) -> None:
        if self.server.users_configured() and not self.server.is_superuser(
            worker.session.user
        ):
            raise RewriteError(
                f"{operation} requires a superuser",
                "42501",
            )

    def _metadata(self):
        return getattr(self.server, "metadata", None)

    def _user(self, name: str):
        metadata = self._metadata()
        if metadata is None:
            raise RewriteError(f"user '{name}' not found", "42704")
        for user in metadata.users:
            if user.name.lower() == name.lower():
                return user
        raise RewriteError(f"user '{name}' not found", "42704")

    def _role_rows(self, name: str | None = None) -> list[dict]:
        metadata = self._metadata()
        if metadata is None:
            return []
        rows = role_rows(metadata)
        if name is None:
            return rows
        matched = [
            row
            for row in rows
            if (row.get("role_name") or "").lower() == name.lower()
        ]
        if not matched:
            raise RewriteError(f"role '{name}' not found", "42704")
        return matched

    def _session_resources(self, worker) -> dict:
        return self.server.session_resources(worker.session.session_id)

    @staticmethod
    def _resource_message(values: dict) -> api.SessionResources:
        return api.SessionResources(
            memory_limit_bytes=int(values.get("memory_limit_bytes") or 0),
            threads=int(values.get("threads") or 0),
            resource_mode=str(values.get("resource_mode") or ""),
            requested_memory_bytes=int(
                values.get("requested_memory_bytes") or 0
            ),
            requested_threads=int(values.get("requested_threads") or 0),
        )

    @staticmethod
    def _config_value(config, path: tuple[str, ...]):
        value = config
        for part in path:
            value = getattr(value, part)
        return value

    # -- read commands -----------------------------------------------------

    def _get_server_info(self, request, worker) -> pa.Table:
        health = self.server.health()
        row = {
            "product_name": "ModeTopDB",
            "server_version": __version__,
            "api_version": __version__,
            "wire_protocol": "mdtpdb.flight",
            "capabilities": list(CAPABILITIES),
            "flight_sql": True,
            "system_views": True,
            "transactions_supported": False,
            "substrait_supported": False,
            "active_sessions": int(health.get("sessions") or 0),
            "catalog_snapshot": int(health.get("catalog_snapshot") or 0),
        }
        return pa.Table.from_pylist([row], schema=SERVER_INFO_SCHEMA)

    def _list_system_views(self, request, worker) -> pa.Table:
        rows = [
            {
                "name": view.name,
                "description": view.description,
                "example_sql": f"SELECT * FROM mdp.{view.name}",
            }
            for view in SYSTEM_VIEWS
        ]
        return pa.Table.from_pylist(rows, schema=SYSTEM_VIEW_SCHEMA)

    def _list_users(self, request, worker) -> pa.Table:
        self._require_superuser(worker, "ListUsers")
        metadata = self._metadata()
        rows = []
        if metadata is not None:
            for user in metadata.users:
                rows.append(
                    {
                        "name": user.name,
                        "oid": int(user.oid),
                        "superuser": bool(user.is_superuser),
                        "must_change_password": bool(
                            user.must_change_password
                        ),
                        "password_set": bool(user.password_hash),
                    }
                )
        return pa.Table.from_pylist(rows, schema=USER_SCHEMA)

    def _get_user(self, request, worker) -> pa.Table:
        user = self._user(request.name)
        if (
            self.server.users_configured()
            and not self.server.is_superuser(worker.session.user)
            and user.name.lower() != (worker.session.user or "").lower()
        ):
            raise RewriteError(
                "permission denied to read another user",
                "42501",
            )
        row = {
            "name": user.name,
            "oid": int(user.oid),
            "superuser": bool(user.is_superuser),
            "must_change_password": bool(user.must_change_password),
            "password_set": bool(user.password_hash),
        }
        return pa.Table.from_pylist([row], schema=USER_SCHEMA)

    def _list_roles(self, request, worker) -> pa.Table:
        self._require_superuser(worker, "ListRoles")
        return pa.Table.from_pylist(
            self._role_rows(),
            schema=ROLE_SCHEMA,
        )

    def _get_role(self, request, worker) -> pa.Table:
        self._require_superuser(worker, "GetRole")
        return pa.Table.from_pylist(
            self._role_rows(request.name),
            schema=ROLE_SCHEMA,
        )

    def _get_settings(self, request, worker) -> pa.Table:
        self._require_superuser(worker, "GetSettings")
        prefix = str(request.prefix or "")
        rows = []
        for name, path, category in _SETTING_PATHS:
            if prefix and not name.startswith(prefix):
                continue
            try:
                value = self._config_value(self.server.config, path)
            except AttributeError:
                continue
            rows.append(
                {
                    "name": name,
                    "value": str(value),
                    "category": category,
                    "mutable": False,
                    "restart_required": True,
                    "source": "config",
                }
            )
        return pa.Table.from_pylist(rows, schema=SETTINGS_SCHEMA)

    def _get_session_resources(self, request, worker) -> pa.Table:
        values = self._session_resources(worker)
        return pa.Table.from_pylist(
            [values],
            schema=SESSION_RESOURCES_SCHEMA,
        )

    def _get_compatibility_info(self, request, worker) -> pa.Table:
        return pa.Table.from_pylist(
            list(_COMPATIBILITY_ROWS),
            schema=COMPATIBILITY_SCHEMA,
        )

    # -- mutations ---------------------------------------------------------

    def _set_session_resources(self, request, worker):
        memory = (
            request.memory_limit_bytes
            if request.HasField("memory_limit_bytes")
            else None
        )
        threads = request.threads if request.HasField("threads") else None
        resource_request = ResourceRequest(
            memory_bytes=memory,
            threads=threads,
            clear_memory=bool(request.reset_memory),
            clear_threads=bool(request.reset_threads),
        )
        values = self.server.apply_session_resources(
            worker.session.session_id,
            worker.session.user,
            resource_request,
        )
        detail = api.SetSessionResourcesResult(
            resources=self._resource_message(values)
        )
        return self._command_result(
            "session resources updated",
            affected=1,
            detail=detail,
        )

    def _create_user(self, request, worker):
        self._require_superuser(worker, "CreateUser")
        self.server.create_user(
            name=request.name,
            password=request.password,
            is_superuser=bool(request.superuser),
        )
        return self._command_result(
            f"user '{request.name}' created",
            affected=1,
        )

    def _drop_user(self, request, worker):
        self._require_superuser(worker, "DropUser")
        result = self.server.drop_user(
            request.name,
            if_exists=bool(request.if_exists),
            user=worker.session.user,
        )
        return self._command_result(
            f"user '{request.name}' "
            + ("dropped" if result.get("dropped") else "not found"),
            affected=1 if result.get("dropped") else 0,
        )

    def _set_password(self, request, worker):
        self.server.change_password(
            request.name,
            request.password,
            worker.session.user,
        )
        return self._command_result(
            f"password changed for '{request.name}'",
            affected=1,
        )

    def _create_role(self, request, worker):
        result = self.server.catalog.create_role(
            request.name,
            user=worker.session.user,
        )
        return self._command_result(
            f"role '{result.get('role', request.name)}' created",
            affected=1,
        )

    def _drop_role(self, request, worker):
        result = self.server.catalog.drop_role(
            request.name,
            if_exists=bool(request.if_exists),
            user=worker.session.user,
        )
        return self._command_result(
            f"role '{request.name}' "
            + ("dropped" if result.get("dropped") else "not found"),
            affected=1 if result.get("dropped") else 0,
        )

    def _grant_role(self, request, worker):
        result = self.server.catalog.grant_role(
            request.role,
            request.user,
            user=worker.session.user,
        )
        return self._command_result(
            f"role '{result['role']}' granted to '{result['user']}'",
            affected=1,
        )

    def _revoke_role(self, request, worker):
        result = self.server.catalog.revoke_role(
            request.role,
            request.user,
            user=worker.session.user,
        )
        return self._command_result(
            f"role '{result['role']}' revoked from '{result['user']}'",
            affected=1 if result.get("revoked") else 0,
        )

    def _alter_default_privileges(self, request, worker):
        kind = (request.object_kind or "table").lower()
        if kind not in {"table", "schema"}:
            raise RewriteError(
                "object_kind must be 'table' or 'schema'",
                "22023",
            )
        self.server.catalog.execute(
            AlterDefaultPrivileges(
                owner=request.owner or None,
                schemas=list(request.schemas),
                privileges=[p.upper() for p in request.privileges],
                object_kind=kind,
                grantees=list(request.grantees),
                revoke=bool(request.revoke),
                grantable=bool(request.grantable),
            ),
            worker.session.current_db,
            user=worker.session.user,
        )
        return self._command_result(
            "default privileges updated",
            affected=len(request.privileges) * len(request.grantees),
        )

    def _backup_metadata(self, request, worker):
        result = self.server.backup_metadata(
            request.path,
            user=worker.session.user,
        )
        detail = api.BackupMetadataResult(
            path=str(result.get("path") or ""),
            size_bytes=int(result.get("size_bytes") or 0),
            source_database=str(result.get("source_database") or ""),
            snapshot_version=int(result.get("snapshot_version") or 0),
        )
        return self._command_result(
            "metadata backup created",
            affected=1,
            detail=detail,
        )

    def _import_duckdb(self, request, worker):
        result = self.server.catalog.import_duckdb(
            request.path,
            request.name or None,
            user=worker.session.user,
        )
        detail = api.ImportDuckDBResult(
            database=str(result.get("database") or ""),
            schemas=int(result.get("schemas") or 0),
            tables=int(result.get("tables") or 0),
            rows=int(result.get("rows") or 0),
            views_skipped=int(result.get("views_skipped") or 0),
            location=str(result.get("location") or ""),
        )
        return self._command_result(
            "DuckDB database imported",
            affected=1,
            detail=detail,
        )

    def _reset_dml_wal(self, request, worker):
        result = self.server.reset_dml_wal(user=worker.session.user)
        detail = api.ResetDmlWalResult(
            status=str(result.get("status") or ""),
            archived_path=str(result.get("archived_path") or ""),
            canceled_jobs=int(result.get("canceled_jobs") or 0),
        )
        return self._command_result(
            "DML WAL reset",
            affected=detail.canceled_jobs,
            detail=detail,
        )

    def _cancel_query(self, request, worker):
        target = request.session_id or worker.session.session_id
        result = self.server.cancel_query(
            target,
            worker.session.user,
        )
        return self._command_result(
            "query cancelled"
            if result.get("cancelled")
            else "query was not running",
            affected=1 if result.get("cancelled") else 0,
        )

    def _kill_session(self, request, worker):
        target = request.session_id or worker.session.session_id
        self.server.kill_session(
            target,
            worker.session.user,
            caller_session_id=worker.session.session_id,
        )
        return self._command_result(
            f"session '{target}' killed",
            affected=1,
        )

    def _compact(self, request, worker):
        self._require_superuser(worker, "Compact")
        result = self.server.compact(
            {
                "database": request.database or None,
                "schema": request.schema or None,
                "table": request.table or None,
                "force": bool(request.force),
            }
        )
        return self._command_result(
            "compaction requested",
            affected=1,
            detail=None,
        )
