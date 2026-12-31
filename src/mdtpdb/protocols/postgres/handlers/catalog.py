# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL catalog/DDL command handlers."""

from __future__ import annotations

from typing import Callable

import pyarrow as pa

from mdtpdb.catalog.api.commands import (
    AlterEnumTypeAddValue,
    CreateEnumType,
    CreateTable,
    CreateTableAs,
    Drop,
    DropEnumType,
)
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.logger import log
from mdtpdb.protocols.postgres.text import empty_reader as _empty_reader
from mdtpdb.protocols.postgres.text import first_line as _first_line
from mdtpdb.protocols.postgres.text import split_sqlstate as _split_sqlstate
from mdtpdb.sql.dispatcher import SqlRequestConflict
from mdtpdb.sql.rewrite import RewriteError


class CatalogCommandMixin:
    """Connection mixin for temporary/catalog DDL handlers."""

    def _handle_temp_drop(self, sql: str, name: str, callback) -> None:
        try:
            reader = self._reader(sql)
        except Exception as exc:
            self.server.record_error()
            code, text = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, text), is_error=True)
            return
        self._temp_tables.discard(name)
        self.send_reader(reader, callback)

    def _handle_catalog(
        self,
        command,
        callback: Callable[..., None],
        sql: str | None = None,
    ) -> None:
        try:
            table = self._sql_dispatcher.execute_catalog_command(
                command,
                self._sql_command_context(),
            )
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except CatalogError as exc:
            message = str(exc).lower()
            missing = "not found" in message or "does not exist" in message

            # A temporary table lives in the session database, not in the
            # catalog: let the session process handle its DROP.
            if (
                sql is not None
                and isinstance(command, Drop)
                and command.kind == "table"
                and missing
            ):
                try:
                    reader = self._reader(sql)
                except Exception as inner:
                    self.server.record_error()
                    code, text = _split_sqlstate(_first_line(inner))
                    callback(("ERROR", code, text), is_error=True)
                    return

                self.send_reader(reader, callback)
                return

            log.info("pg: catalog command failed: %s", exc)
            self.server.record_error()
            message = str(exc)
            lowered = message.lower()
            if "permission denied" in lowered:
                code = "42501"
            elif missing:
                code = "42704"
            elif (
                "currently open database" in lowered
                or "last database" in lowered
                or "active readers" in lowered
            ):
                code = "55006"
            elif "not empty" in lowered or "owns objects" in lowered:
                code = "2BP01"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except Exception as exc:
            log.exception("pg: catalog command failed")
            self.server.record_error()
            callback(("ERROR", "XX000", _first_line(exc)), is_error=True)
            return

        reader = _empty_reader() if table is None else self._arrow_reader(table)
        if self._needs_enum_context_refresh(command, sql):
            self._refresh_enum_catalog_context()
        self.send_reader(reader, callback)

    def _needs_enum_context_refresh(self, command, sql: str | None) -> bool:
        if isinstance(
            command,
            (CreateEnumType, DropEnumType, AlterEnumTypeAddValue),
        ):
            return True
        if isinstance(command, (CreateTable, CreateTableAs)):
            text = sql or getattr(command, "select_sql", "") or ""
            return "ENUM(" in text.upper()
        return False

    def _refresh_enum_catalog_context(self) -> None:
        """Rebuild this connection's catalog snapshot after enum DDL.

        `format_type` and function-definition helpers snapshot `pg_type` when
        the DataFusion context is built. A new enum type needs a rebuilt context
        for psql `\\d` and similar clients; the lazy `pg_type`/`pg_enum`
        providers themselves reflect new rows immediately.
        """
        riffq_server = getattr(self, "riffq_server", None)
        switch_context = getattr(
            riffq_server, "set_connection_database", None
        )
        if not callable(switch_context) or not self.database:
            return
        log.debug("pg: refreshing catalog context after enum DDL")
        try:
            switch_context(self.conn_id, str(self.database), self.user)
        except Exception:
            log.exception("pg: failed to refresh catalog context after enum DDL")

    def _handle_create_table_as(self, command, callback) -> None:
        self._query_session_used = True
        try:
            self._login()
            self._sql_dispatcher.execute_create_table_as(
                command,
                self._sql_command_context(),
            )
        except SqlRequestConflict as exc:
            self.server.record_error()
            callback(("ERROR", "55000", str(exc)), is_error=True)
            return
        except ValueError as exc:
            self.server.record_error()
            callback(("ERROR", "22023", str(exc)), is_error=True)
            return
        except CatalogError as exc:
            self.server.record_error()
            message = str(exc)
            if "permission denied" in message.lower():
                code = "42501"
            elif "already exists" in message:
                code = "42P07"
            elif "database" in message and "not found" in message:
                code = "3D000"
            elif "schema" in message and "not found" in message:
                code = "3F000"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        if self._needs_enum_context_refresh(
            command, getattr(command, "select_sql", None)
        ):
            self._refresh_enum_catalog_context()
        self.send_reader(_empty_reader(), callback)

    def _handle_default_privileges(self, command, callback) -> None:
        try:
            self._sql_dispatcher.execute_catalog_command(
                command,
                self._sql_command_context(),
            )
        except CatalogError as exc:
            self.server.record_error()
            message = str(exc)
            if "permission denied" in message.lower():
                code = "42501"
            elif "does not exist" in message.lower():
                code = "42704"
            elif "not found" in message.lower():
                code = "3F000"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        table = pa.table(
            {
                "status": ["ok"],
                "action": ["REVOKE" if command.revoke else "GRANT"],
                "object_kind": [command.object_kind],
                "grantees": [", ".join(command.grantees)],
            }
        )
        self.send_reader(self._arrow_reader(table), callback)
