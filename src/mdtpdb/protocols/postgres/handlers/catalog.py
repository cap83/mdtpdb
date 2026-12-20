# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL catalog/DDL command handlers."""

from __future__ import annotations

from typing import Callable

import pyarrow as pa

from mdtpdb.catalog.api.commands import Drop
from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.runtime.idempotency import normalize_request_id, operation_token
from mdtpdb.runtime.logger import log
from mdtpdb.protocols.postgres.text import empty_reader as _empty_reader
from mdtpdb.protocols.postgres.text import first_line as _first_line
from mdtpdb.protocols.postgres.text import split_sqlstate as _split_sqlstate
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
            table = self.server.catalog.execute(
                command,
                self.database,
                user=self.user,
            )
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
        self.send_reader(reader, callback)

    def _handle_create_table_as(self, command, callback) -> None:
        state = None
        request_id = None
        claimed = False
        if command.request_id:
            try:
                request_id = normalize_request_id(command.request_id)
            except ValueError as exc:
                self.server.record_error()
                callback(("ERROR", "22023", str(exc)), is_error=True)
                return
            try:
                previous = self.server.catalog.claim_request(
                    request_id,
                    "ctas",
                )
            except CatalogError as exc:
                self.server.record_error()
                callback(("ERROR", "55000", str(exc)), is_error=True)
                return
            except Exception as exc:
                self.server.record_error()
                callback(("ERROR", "XX000", _first_line(exc)), is_error=True)
                return
            if previous is not None:
                self.send_reader(_empty_reader(), callback)
                return
            claimed = True

        try:
            state = self.server.catalog.begin_promotion(
                command.parts,
                self.database,
                user=self.user,
                replace=command.replace,
                if_not_exists=command.if_not_exists,
                operation_id=(
                    operation_token(request_id) if request_id else None
                ),
            )

            if state.get("skip"):
                if request_id:
                    try:
                        self.server.catalog.record_request(
                            request_id,
                            "ctas",
                            state,
                        )
                    except Exception:
                        log.exception(
                            "pg: cannot record CTAS request %s",
                            request_id,
                        )
                        try:
                            self.server.catalog.release_request(request_id)
                        except Exception:
                            log.exception(
                                "pg: cannot release CTAS request %s",
                                request_id,
                            )
                self.send_reader(_empty_reader(), callback)
                return

            self._login()
            rows, columns = self.server.export_session_parquet(
                self._session_id,
                command.select_sql,
                state["temp_path"],
                state["file_path"],
            )
            state["rows"] = rows
            state["columns"] = columns
            result = self.server.catalog.finish_promotion(state)
            if request_id:
                try:
                    self.server.catalog.record_request(
                        request_id,
                        "ctas",
                        result,
                    )
                except Exception:
                    log.exception(
                        "pg: cannot record CTAS request %s",
                        request_id,
                    )
                    try:
                        self.server.catalog.release_request(request_id)
                    except Exception:
                        log.exception(
                            "pg: cannot release CTAS request %s",
                            request_id,
                        )

        except CatalogError as exc:
            self._cleanup_promotion(state)
            if claimed:
                try:
                    self.server.catalog.release_request(request_id)
                except Exception:
                    log.exception(
                        "pg: cannot release CTAS request %s",
                        request_id,
                    )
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
            self._cleanup_promotion(state)
            if claimed:
                try:
                    self.server.catalog.release_request(request_id)
                except Exception:
                    log.exception(
                        "pg: cannot release CTAS request %s",
                        request_id,
                    )
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return

        except Exception as exc:
            self._cleanup_promotion(state)
            if claimed:
                try:
                    self.server.catalog.release_request(request_id)
                except Exception:
                    log.exception(
                        "pg: cannot release CTAS request %s",
                        request_id,
                    )
            self.server.record_error()
            code, message = _split_sqlstate(_first_line(exc))
            callback(("ERROR", code, message), is_error=True)
            return

        self.send_reader(_empty_reader(), callback)

    def _handle_default_privileges(self, command, callback) -> None:
        try:
            self.server.catalog.execute(
                command,
                self.database,
                user=self.user,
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
