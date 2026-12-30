# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Protocol-neutral SQL command execution.

The PostgreSQL and Arrow Flight adapters have different wire formats, error
mapping and result transport, but the same catalog/DDL/CTAS/DML semantics.
This module is the shared execution layer; protocol handlers keep only their
protocol-specific compatibility and transport logic.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa

from mdtpdb.catalog.api.commands import (
    CommandError,
    ShowDatabases,
    ShowSchemas,
    ShowTables,
    parse_command,
    parse_create_table_as,
)
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.idempotency import normalize_request_id, operation_token
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.resources import (
    RESOURCE_MEMORY_SETTING,
    RESOURCE_THREADS_SETTING,
    parse_resource_setting,
)
from mdtpdb.sql.admin import (
    AdminSqlExecutor,
    parse_role_command,
    parse_use_database,
    parse_user_command,
)
from mdtpdb.sql.rewrite import RewriteError
from mdtpdb.sql.text import strip_leading_comments


@dataclass
class SqlCommandContext:
    """Session context needed to execute a protocol-neutral command."""

    user: str | None
    database: str | None
    session_id: str | None = None
    temp_tables: set[str] = field(default_factory=set)


class SqlRequestConflict(RuntimeError):
    """A durable request-id was already claimed by another operation."""


class SqlSessionRequired(RuntimeError):
    """Statement must run inside the session worker (e.g. temporary tables)."""


class SqlCommandDispatcher:
    """Execute catalog DDL, CTAS and DML for all SQL-facing adapters."""

    def __init__(self, server) -> None:
        self.server = server
        self._admin = AdminSqlExecutor(server)

    def execute_catalog_command(
        self,
        command,
        context: SqlCommandContext,
    ) -> pa.Table | None:
        return self.server.catalog.execute(
            command,
            context.database,
            user=context.user,
        )

    def submit_dml(self, sql: str, context: SqlCommandContext):
        return self.server.submit_dml(
            sql,
            context.user,
            context.database,
            temp_tables=context.temp_tables,
        )

    def execute_create_table_as(
        self,
        command,
        context: SqlCommandContext,
    ) -> int:
        state = None
        request_id = None
        claimed = False
        success = False
        try:
            if command.request_id:
                request_id = normalize_request_id(command.request_id)
                try:
                    previous = self.server.catalog.claim_request(
                        request_id,
                        "ctas",
                    )
                except CatalogError as exc:
                    raise SqlRequestConflict(str(exc)) from exc
                if previous is not None:
                    success = True
                    return 0
                claimed = True

            state = self.server.catalog.begin_promotion(
                command.parts,
                context.database,
                user=context.user,
                replace=command.replace,
                if_not_exists=command.if_not_exists,
                operation_id=(
                    operation_token(request_id) if request_id else None
                ),
            )
            if state.get("skip"):
                if request_id:
                    self._record_request(request_id, state)
                success = True
                return 0

            if not context.session_id:
                raise RuntimeError("session is not available for CTAS")
            target_name = ".".join(str(part) for part in command.parts)
            rows, columns = self.server.export_session_parquet(
                context.session_id,
                command.select_sql,
                state["temp_path"],
                state["file_path"],
                profile_context={
                    "statement_class": "CTAS",
                    "target": target_name,
                    "profile_sql": (
                        f"CREATE TABLE {target_name} AS {command.select_sql}"
                    ),
                },
            )
            state["rows"] = rows
            state["columns"] = columns
            result = self.server.catalog.finish_promotion(state)
            if request_id:
                self._record_request(request_id, result)
            success = True
            return int(rows or 0)
        except Exception:
            if claimed:
                self._release_request(request_id)
            raise
        finally:
            if not success and state is not None:
                self._cleanup_promotion(state)

    def apply_session_resources(self, request, context: SqlCommandContext) -> dict:
        if not context.session_id:
            raise RuntimeError("session is not available for resource settings")
        return self.server.apply_session_resources(
            context.session_id,
            context.user,
            request,
        )

    def execute_update(self, sql: str, context: SqlCommandContext) -> int:
        """Execute one Flight-SQL update statement synchronously."""

        text = strip_leading_comments(sql).strip()
        if not text:
            raise RewriteError("empty update statement", "42601")
        use_database = parse_use_database(text)
        if use_database is not None:
            if not context.session_id:
                raise RewriteError(
                    "USE requires an active session",
                    "08003",
                )
            self.server.use_session_database(
                context.session_id,
                use_database,
                requester=context.user,
            )
            return 0
        user_command = parse_user_command(text)
        if user_command is not None:
            self._admin.execute_user(user_command, user=context.user)
            return 0
        role_command = parse_role_command(text)
        if role_command is not None:
            self._admin.execute_role(role_command, user=context.user)
            return 0
        lowered = text.lower()
        if (
            RESOURCE_MEMORY_SETTING in lowered
            or RESOURCE_THREADS_SETTING in lowered
        ):
            request = parse_resource_setting(text)
            if request is not None:
                self.apply_session_resources(request, context)
                return 0
        try:
            command = parse_command(text)
        except CommandError as exc:
            raise RewriteError(str(exc), "42601") from exc
        if command is not None:
            if isinstance(command, (ShowDatabases, ShowSchemas, ShowTables)):
                raise RewriteError(
                    "SHOW is a query, not an update",
                    "0A000",
                )
            self.execute_catalog_command(command, context)
            return 0

        try:
            create_as = parse_create_table_as(text)
        except CommandError as exc:
            raise RewriteError(str(exc), "42601") from exc
        if create_as is not None:
            return self.execute_create_table_as(create_as, context)

        job = self.submit_dml(text, context)
        if job is None:
            first = text.lstrip().split(None, 1)[0].lower()
            if first in ("insert", "update", "delete"):
                raise SqlSessionRequired(text)
            raise RewriteError(
                "statement is not a supported update",
                "0A000",
            )
        if getattr(job.spec, "kind", "") == "reorder":
            wait_attr = getattr(job, "wait", False)
            if callable(wait_attr):
                wait_attr = False
            wait = bool(
                getattr(job.spec, "wait", False)
                or getattr(job, "wait_requested", False)
                or wait_attr
            )
            if not wait:
                # REORDER is a maintenance job. Flight SQL Update has no
                # operation-id field, so return after enqueue; callers can
                # inspect mdp.dml_queue or append WAIT to block.
                return 0
        return self.wait_for_dml(job)

    def wait_for_dml(self, job, timeout: float | None = None) -> int:
        """Wait for a submitted DML job and return its affected row count."""

        if timeout is None:
            timeout = getattr(job, "wait_timeout", None)
        deadline = (
            time.monotonic() + float(timeout)
            if timeout is not None
            else None
        )
        status = str(getattr(job, "status", "") or "")
        row: dict = {}
        while True:
            row = self.server.get_dml_job(job.operation_id) or {}
            status = str(row.get("status") or status or "")
            if status not in ("queued", "running", ""):
                break
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeError("DML wait timed out")
            time.sleep(0.02)
        if status != "succeeded":
            message = row.get("error") or f"DML {status}"
            code = row.get("error_code")
            if code:
                message = f"{code}: {message}"
            raise RuntimeError(message)
        return int(row.get("rows_affected") or 0)

    def _record_request(self, request_id: str, result) -> None:
        try:
            self.server.catalog.record_request(
                request_id,
                "ctas",
                result,
            )
        except Exception:
            log.exception("ctas: cannot record request %s", request_id)
            self._release_request(request_id)

    def _release_request(self, request_id: str | None) -> None:
        if not request_id:
            return
        try:
            self.server.catalog.release_request(request_id)
        except Exception:
            log.exception("ctas: cannot release request %s", request_id)

    @staticmethod
    def _cleanup_promotion(state) -> None:
        if not state:
            return
        for key in ("temp_path", "file_path"):
            try:
                Path(state[key]).unlink(missing_ok=True)
            except (OSError, KeyError):
                pass
