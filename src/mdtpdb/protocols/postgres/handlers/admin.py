# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL backup/import and session-administration handlers."""

from __future__ import annotations

from typing import Callable

import pyarrow as pa

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.resources import ResourceLimitError
from mdtpdb.protocols.postgres.text import (
    empty_reader as _empty_reader,
    first_line,
    split_sqlstate,
)
from mdtpdb.sql.admin import AdminSqlCall
from mdtpdb.sql.rewrite import RewriteError


class AdminCommandMixin:
    """Connection mixin for backup/import, cancel/kill and resource requests."""

    def _handle_use_database(
        self,
        database: str,
        callback: Callable[..., None],
    ) -> None:
        try:
            self._cancel_active_reader()
            self._login()
            result = self.server.use_session_database(
                self._session_id,
                database,
                requester=self.user,
            )
            riffq_server = getattr(self, "riffq_server", None)
            switch_context = getattr(
                riffq_server, "set_connection_database", None
            )
            if callable(switch_context):
                switch_context(
                    self.conn_id,
                    str(result.get("database") or database),
                    self.user,
                )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "3D000", str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return
        self.database = str(result.get("database") or database)
        self.send_reader(_empty_reader(), callback)

    def _handle_backup_metadata(
        self,
        path: str,
        callback: Callable[..., None],
    ) -> None:
        try:
            table = self._admin_sql.execute_call(
                AdminSqlCall(
                    "mdp_backup_metadata",
                    {"path": path},
                ),
                user=self.user,
                session_id=self._session_id,
            )
            self.send_reader(self._arrow_reader(table), callback)
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
        except CatalogError as exc:
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)
        except Exception as exc:
            log.exception("pg: metadata backup failed")
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)

    def _handle_import_duckdb(
        self,
        path: str,
        name: str | None,
        callback: Callable[..., None],
    ) -> None:
        try:
            table = self._admin_sql.execute_call(
                AdminSqlCall(
                    "mdp_import_duckdb",
                    {"path": path, "name": name},
                ),
                user=self.user,
                session_id=self._session_id,
            )
            self.send_reader(self._arrow_reader(table), callback)
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
        except CatalogError as exc:
            self.server.record_error()
            code = (
                "42501"
                if "permission denied" in str(exc).lower()
                else "XX000"
            )
            callback(("ERROR", code, str(exc)), is_error=True)
        except Exception as exc:
            log.exception("pg: DuckDB import failed")
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)

    def _handle_cancel(self, session_id: str, callback) -> None:
        try:
            table = self._admin_sql.execute_call(
                AdminSqlCall("mdp_cancel", {"session_id": session_id}),
                user=self.user,
                session_id=self._session_id,
            )
            self.send_reader(self._arrow_reader(table), callback)
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)

    def _handle_kill(self, session_id: str, callback) -> None:
        try:
            table = self._admin_sql.execute_call(
                AdminSqlCall("mdp_kill", {"session_id": session_id}),
                user=self.user,
                session_id=self._session_id,
            )
            self.send_reader(self._arrow_reader(table), callback)
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)

    def _handle_session_setting(
        self,
        name: str,
        value: str,
        callback: Callable[..., None],
    ) -> None:
        """Apply a session option addressed through PostgreSQL SET/RESET."""
        try:
            self._cancel_active_reader()
            self._login()
            self.server.set_session_setting(
                self._session_id,
                name,
                value,
                requester=self.user,
            )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return
        self.send_reader(_empty_reader(), callback)

    def _handle_resource_request(self, request, callback) -> None:
        try:
            self._login()
            result = self.server.apply_session_resources(
                self._session_id,
                self.user,
                request,
            )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except ResourceLimitError as exc:
            self.server.record_error()
            callback(("ERROR", "22023", str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "memory_limit_bytes": [result["memory_limit_bytes"]],
                "threads": [result["threads"]],
                "resource_mode": [result["resource_mode"]],
                "requested_memory_bytes": [result["requested_memory_bytes"]],
                "requested_threads": [result["requested_threads"]],
            }
        )

        self.send_reader(self._arrow_reader(table), callback)
