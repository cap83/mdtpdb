# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL backup/import and session-administration handlers."""

from __future__ import annotations

from typing import Callable

import pyarrow as pa

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.resources import ResourceLimitError
from mdtpdb.protocols.postgres.text import first_line, split_sqlstate
from mdtpdb.sql.rewrite import RewriteError


class AdminCommandMixin:
    """Connection mixin for backup/import, cancel/kill and resource requests."""

    def _handle_backup_metadata(
        self,
        path: str,
        callback: Callable[..., None],
    ) -> None:
        try:
            result = self.server.backup_metadata(path, user=self.user)
            table = pa.table(
                {
                    "path": [result["path"]],
                    "size_bytes": [int(result["size_bytes"])],
                    "source_database": [result["source_database"]],
                    "snapshot_version": [int(result["snapshot_version"])],
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
        except PermissionError as exc:
            self.server.record_error()
            callback(("ERROR", "42501", str(exc)), is_error=True)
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
            result = self.server.catalog.import_duckdb(
                path,
                name,
                user=self.user,
            )
            table = pa.table(
                {
                    "database": [result["database"]],
                    "schemas": [result["schemas"]],
                    "tables": [result["tables"]],
                    "rows": [result["rows"]],
                    "views_skipped": [result["views_skipped"]],
                    "location": [result["location"]],
                }
            )
            self.send_reader(self._arrow_reader(table), callback)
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
            result = self.server.cancel_query(session_id, self.user)
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "session_id": [result["session_id"]],
                "user_name": [result["user_name"]],
                "cancelled": [result["cancelled"]],
            }
        )
        self.send_reader(self._arrow_reader(table), callback)

    def _handle_kill(self, session_id: str, callback) -> None:
        try:
            result = self.server.kill_session(
                session_id,
                self.user,
                caller_session_id=self._session_id,
            )
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = split_sqlstate(first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "session_id": [result["session_id"]],
                "user_name": [result["user_name"]],
                "killed": [result["killed"]],
            }
        )
        self.send_reader(self._arrow_reader(table), callback)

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
